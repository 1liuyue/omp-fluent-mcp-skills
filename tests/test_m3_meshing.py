"""Failure and transfer cases for the mesh handoff, without a license or local projects."""
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import h5py
import numpy as np

from omp_platform.geometry.features import match_faces
from omp_platform.meshing import evaluate_mesh_quality, measured_mesh_quality
from omp_platform.meshing.binding import check_binding, prior_budget_failure, selected_mesh, sizing_advice
from omp_platform.meshing.refinement import _comparison_basis, resource_envelope
from omp_platform.meshing.feedback import _wall_decision, _wall_measurements, design_boundary_layer, predict_mesh_resources
from omp_platform.meshing.quality import native_gate, native_mesh_check
from omp_platform.project import check_project, init_project, init_project_run, register_input_file
from omp_platform.store import RunStore, sha256_file
from pyfluent_mcp_compat.backends.meshing import capture_mesh_check
from pyfluent_mcp_compat.server import OmpMcpServer
from omp_platform.tx import compile_transaction_plan
from omp_platform.ir import compile_case_graph
from tests.test_v5_ir_v4 import graph


def cad_graph():
    plan=dict(method='fluent-watertight-polyhexcore',profile='internal-steady-rans',max_cells=10000,
              min_size_m=.0001,max_size_m=.001,layers=4,first_height_m=.0001,growth=1.15,
              remaining_wall='shell',selectors={'feed':[dict(normal=[1,0,0])]},tolerance=.01)
    raw = graph()
    raw.update(project_slug="duct-study", source=dict(kind="cad", dimension=3,
               rel_path="inputs/geometry/part.stp", coord_unit="m", sha256="b"*64),
               mesh_intent=dict(backend="fluent-watertight", domain_extraction="direct_fluid", recipe=plan),
               topology=dict(regions=dict(flow=dict(kind="fluid", zone="flow", material="gas"))),
               boundaries={"feed": dict(kind="velocity-inlet", zone="p1", region="flow", direction="normal-scalar",
                                        values={"velocity_m_s":2.}),
                           "shell": dict(kind="wall", zone="skin", region="flow")}, observations={})
    return raw


class MeshContracts(unittest.TestCase):
    def test_ambiguous_rotated_ports_and_curve(self):
        normal=[0,math.sqrt(.5),math.sqrt(.5)]
        faces=[dict(planar=True,id=x,area_m2=.01,outward_normal=normal,centroid_m=[i,0,0])
               for i,x in enumerate(('b','a'))]
        faces.append(dict(planar=False,id='c',surface='Cylinder',area_m2=.01))
        self.assertFalse(match_faces(faces,{'feed':{'normal':normal}})['bindings'])
        self.assertEqual(match_faces(faces[::-1],{'feed':dict(normal=normal,centroid_m=[1,0,0]),
                         'sleeve':dict(surface='Cylinder')})['bindings'],{'feed':'a','sleeve':'c'})
        self.assertFalse(match_faces(faces,{'feed':dict(normal=[0,1,0])})['bindings'])

    def test_small_openings_require_explicit_face_disambiguation(self):
        normal = [0., -1., 0.]
        faces = [
            dict(id='outer-wall', planar=True, area_m2=.047974867, outward_normal=normal,
                 centroid_m=[.3, -.04, 0.]),
            dict(id='small-port-a', planar=True, area_m2=1.2566e-5, outward_normal=normal,
                 centroid_m=[.2, -.1, 0.]),
            dict(id='small-port-b', planar=True, area_m2=1.2566e-5, outward_normal=normal,
                 centroid_m=[.4, -.1, 0.]),
        ]
        ambiguous = match_faces(faces, {'side_port': {'normal': normal}})
        self.assertEqual(ambiguous['status'], 'confirmation_required')
        self.assertEqual(set(ambiguous['candidates']['side_port']),
                         {'outer-wall', 'small-port-a', 'small-port-b'})
        self.assertEqual(ambiguous['bindings'], {})

        separated = match_faces(faces, {
            'side_port_a': {'normal': normal, 'area_m2': 1.2566e-5, 'centroid_m': [.2, -.1, 0.]},
            'side_port_b': {'normal': normal, 'area_m2': 1.2566e-5, 'centroid_m': [.4, -.1, 0.]},
        })
        self.assertEqual(separated['status'], 'matched')
        self.assertEqual(separated['bindings'], {'side_port_a': 'small-port-a', 'side_port_b': 'small-port-b'})

    def test_disjoint_role_faces_are_summed_and_not_duplicated(self):
        faces=[dict(id=str(x),planar=True,area_m2=1.,centroid_m=[x,0,0],outward_normal=[0,1,0]) for x in (-1,1)]
        params=dict(zones={'port':'edge'},cad=dict(volume_m3=3.,roles={'port':faces}),recipe=dict(tolerance=.01))
        zone=dict(area_m2=2.,centroid_m=[0,0,0],mean_normal=[0,1,0])
        data=dict(volume_m3=3.,zones={'edge':zone})
        check_binding(data,params)
        self.assertEqual(zone['cad_faces'],['-1','1'])
        for update in (dict(area_m2=1.),dict(mean_normal=[1,0,0]),dict(centroid_m=[1,0,0])):
            with self.assertRaises(ValueError):
                check_binding(dict(data,zones={'edge':dict(zone,**update)}),params)
        with self.assertRaisesRegex(ValueError,'incomplete'):
            check_binding(dict(data,zones={'edge':zone,'extra':zone}),params)

    def test_step_cannot_bypass_mesh_stage(self):
        raw = cad_graph()
        plan = raw["mesh_intent"]["recipe"]
        frozen = compile_case_graph(raw)
        spec, physical = frozen["spec"], frozen["physical_sha256"]

        def revised(**changes):
            intent = dict(raw["mesh_intent"], recipe=dict(plan, **changes))
            return compile_case_graph(dict(raw, mesh_intent=intent))

        with self.assertRaises(ValueError):
            compile_transaction_plan(spec,{'load_source':True},registered_source='part.stp')
        with self.assertRaises(ValueError):
            compile_transaction_plan(spec,{'build_mesh':True},registered_source='part.stp',boundary_areas={'p1':3})
        for bad in (dict(selectors={}),dict(first_height_m=float('inf')),dict(max_cells=-1),dict(growth=1.),
                    dict(method='external-mesh-import')):
            with self.assertRaises(ValueError):
                revised(**bad)
        self.assertEqual(revised(layers=8)["physical_sha256"],physical)

        # CAD units describe the mesher input, not the eventual solver mesh.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = Path(init_project(root, 'duct-study')['project_dir'])
            cad = root / 'part.stp'
            cad.write_bytes(b'CAD registration fixture')
            entry = register_input_file(project, cad)
            raw['source'].update(coord_unit='mm', sha256=entry['sha256'])
            spec_file = project / 'project.json'
            spec_file.write_text(json.dumps(raw))
            self.assertEqual(check_project(project)['route'], 'mesh_only')
            raw["execution"] = dict(initialization="standard", stages=[dict(iterations=100)])
            raw["boundaries"]["exit"] = dict(kind="pressure-outlet", zone="p2", region="flow",
                                               values={"gauge_pressure_pa": 0.})
            plan['selectors']['exit'] = [dict(normal=[-1, 0, 0])]
            spec_file.write_text(json.dumps(raw))
            self.assertEqual(check_project(project)['route'], 'mesh_then_solve')

    check_text = 'minimum volume (m3): 1e-4\nminimum face area (m2): 1e-3\n Checking mesh.......\nDone.\n'

    def test_mesh_check_drains_late_done_and_rejects_missing_or_invalid_tail(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'check.trn'
            for tail in ('Done.\n', '', 'Warning: face pairing\nDone.\n'):
                with self.subTest(tail=tail), patch('pyfluent_mcp_compat.backends.meshing.Event') as event:
                    session = Mock()
                    stream = session.transcript
                    session.settings.mesh.check.side_effect = lambda: path.write_text(self.check_text[:-6])

                    def drain(timeout):
                        self.assertGreater(timeout, 0)
                        stream.stop.assert_not_called()
                        with path.open('a') as out:
                            out.write(tail)
                        stream.register_callback.call_args.args[0](tail)
                        return event.return_value.set.called

                    event.return_value.wait.side_effect = drain
                    if tail == 'Done.\n':
                        self.assertEqual(capture_mesh_check(session, path)['minimum_volume'], 1e-4)
                    else:
                        reason = 'mesh_topology_corrupt' if tail else 'incomplete_native_mesh_report'
                        with self.assertRaisesRegex(ValueError, reason):
                            capture_mesh_check(session, path)
                    stream.unregister_callback.assert_called_once_with(stream.register_callback.return_value)
                    stream.stop.assert_called_once()

    def test_native_centroid_correction_is_counted_without_masking_diagnostics(self):
        info = 'Info: Used modified centroid in 46 cell(s) to prevent left-handed faces...\n'
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'check.trn'
            path.write_text(self.check_text.replace('Done.', info + 'Done.'))
            self.assertEqual(native_mesh_check(path)['modified_centroid_cells'], 46)
            for suffix in ('', 'Info: other diagnostic\nDone.', 'Warning: skew\nDone.', info + 'Done.'):
                path.write_text(self.check_text.replace('Done.', info + suffix))
                with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                    native_mesh_check(path)

    def test_topology_does_not_pass_from_quality_or_done_alone(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'check.trn'
            for text in ('Done.', self.check_text[:-6], self.check_text * 2, self.check_text + 'Warning: face pairing',
                         self.check_text.replace('1e-4', '0'), self.check_text.replace('1e-3', 'NaN'),
                         self.check_text.replace('Done', 'Error: invalid faces\nDone')):
                path.write_text(text)
                with self.subTest(text=text), self.assertRaises(ValueError):
                    native_mesh_check(path)

    def test_budget_advice_is_not_a_polyhedral_count(self):
        recipe = dict(method='gmsh-hxt-bl-poly', max_size_m=.5, max_cells=4, layers=3)
        cad = dict(volume_m3=1., roles={'skin': [{'area_m2': 1.}], 'exit': [{'area_m2': 2.}]})
        kinds = {'skin': 'wall', 'exit': 'pressure-outlet'}
        advice = sizing_advice(cad, recipe, kinds)
        self.assertEqual(advice['uniform_cube_count'], 8)
        self.assertEqual(advice['wall_prism_estimate'], 30)
        self.assertIsNone(advice['final_cell_count'])
        self.assertNotIn('wall_prism_estimate', sizing_advice(cad, dict(recipe, method='fluent-watertight-polyhexcore'), kinds))

    def test_only_repeated_final_overrun_blocks_frozen_mesh(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(init_project(Path(tmp), 'mesh-history')['project_dir'])
            store = RunStore(init_project_run(project, decision='test mesh admission')['run_dir'])
            params = dict(recipe=dict(method='gmsh-hxt-bl-poly', max_cells=500, max_size_m=.02), cad=dict(volume_m3=.01))
            request = dict(patch={'build_mesh': True}, snapshot_sha256='same', context=dict(host=dict(profile_sha256='host')),
                           compiled_ops=[dict(op_type='build_mesh', params=params)])
            for detail in ('gmsh_failed:cell_budget_exceeded', 'cell_budget_exceeded'):
                tx, _ = store.begin_transaction(layer='mesh', idempotency_key=detail, preview_sha256='test', request=request)
                store.finalize_transaction(tx_id=tx['tx_id'], status='rolled_back',
                                           error=dict(stage='mesh', detail=detail, final_cell_count=630))
                prior = prior_budget_failure(store, 'same', 'host')
                if detail.startswith('gmsh_failed'):
                    self.assertIsNone(prior)
                else:
                    self.assertEqual(prior['tx_id'], tx['tx_id'])
                    self.assertEqual((prior['final_cell_count'], prior['max_cells']), (630, 500))
            self.assertIsNone(prior_budget_failure(store, 'different', 'host'))
            self.assertIsNone(prior_budget_failure(store, 'same', 'new-host'))

    def test_committed_mesh_and_native_ranges_are_bound_together(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = Path(init_project(root, 'import-study')['project_dir'])
            source = root / 'volume.msh'
            source.write_bytes(b'mesh input')
            entry = register_input_file(project, source)
            method = 'external-mesh-import'
            raw = graph()
            raw.update(project_slug="import-study", confirmed=True, origin="test",
                       resources=dict(cores=1, memory_gb=1., wall_time_s=60, min_free_disk_gb=1.),
                       topology=dict(regions={"flow":dict(kind="fluid", zone="flow", material="gas")}),
                       boundaries={"shell":dict(kind="wall", zone="skin", region="flow")}, observations={},
                       mesh_intent=dict(backend="external-import", domain_extraction="direct_fluid",
                                        recipe=dict(method=method, profile="laminar-channel", max_cells=1000,
                                                    producer_tool="test", topology="hex")),
                       source=dict(kind="mesh", dimension=3, rel_path=entry["rel_path"],
                                   coord_unit="m", sha256=entry["sha256"]))
            raw['source']['cell_count'] = 1001
            with self.assertRaisesRegex(ValueError, 'source.cell_count=1001 exceeds mesh.max_cells=1000'):
                compile_case_graph(raw)
            raw['source']['cell_count'] = 1
            (project / 'project.json').write_text(json.dumps(raw))
            run = init_project_run(project, decision='inspect registered mesh')
            store = RunStore(run['run_dir'])
            server = OmpMcpServer(backend_mode='fake', allowed_roots=[root])
            args = {'run_dir': run['run_dir']}
            for key, data in [('empty', None), ('metadata', {'description': 'mesh_rel_path'})]:
                other, _ = store.begin_transaction(layer='mesh', idempotency_key=key, preview_sha256='test', request={})
                store.finalize_transaction(tx_id=other['tx_id'], status='committed', readback=data)
            self.assertEqual(server.call_tool('mesh_audit', args)['handoff']['verdict'], 'UNKNOWN')
            tx, _ = store.begin_transaction(layer='mesh', idempotency_key='mesh-1', preview_sha256='test', request={})
            folder = store.run_dir / 'setup' / 'mesh' / method / tx['tx_id']
            folder.mkdir(parents=True)
            volume, report, ranges = (folder / name for name in ('volume.cas.h5', 'native-quality.trn', 'ranges.json'))
            volume.write_bytes(b'volume')
            check = folder / 'native-check.trn'
            check.write_text(self.check_text)
            report.write_bytes(b'Minimum Orthogonal Quality = 0.5\nMaximum Aspect Ratio = 2')
            ranges.write_text(json.dumps({'orthogonal-quality': [.5, 1], 'aspect-ratio': [1, 2], 'cell-equiangle-skew': [0, .4]}))
            quality = dict(metrics=dict(min_cell_volume=.1, min_orthogonal_quality=.5, max_skewness=.4, max_aspect_ratio=2),
                           cell_types=[4], native_report_sha256=sha256_file(report), native_ranges_sha256=sha256_file(ranges))
            quality['native_check_sha256'] = sha256_file(check)
            receipt = dict(tx_id=tx['tx_id'], method=method, mesh_rel_path=volume.relative_to(store.run_dir).as_posix(),
                           input_sha256=entry['sha256'], mesh_sha256=sha256_file(volume), cell_count=1,
                           quality=quality, boundary_areas={'skin': 1.}, native_check=native_mesh_check(check),
                           topology=dict(cell_zones=['flow'], boundary_zones={'skin': 'wall'}))
            receipt.update(elapsed_s=2., disk_bytes=200, peak_sampled_rss_bytes=500,
                           signature=dict(profile_sha256='a', topology='hex', equations=raw['physics'],
                                          species=[], precision='double', cores=1))
            store.finalize_transaction(tx_id=tx['tx_id'], status='committed', readback=receipt, boundary_areas={'skin': 1.})
            spec = store.verify_spec_snapshot_integrity()['spec']
            self.assertEqual(selected_mesh(store, spec)[0], volume)
            envelope = resource_envelope([store.run_dir], 3, stage='mesh')
            self.assertEqual(envelope['observed_rate_envelope']['disk_bytes'], [600., 600.])
            self.assertEqual(envelope['signature']['method'], 'external-mesh-import')
            handoff = server.call_tool('mesh_audit', args)['handoff']
            self.assertEqual(handoff['verdict'], 'EVIDENCE-COMPLETE')
            over = dict(spec, mesh_intent=dict(spec['mesh_intent'], recipe=dict(spec['mesh_intent']['recipe'], max_cells=0)))
            with self.assertRaisesRegex(ValueError, 'cell_budget_exceeded'):
                selected_mesh(store, over)
            self.assertEqual(handoff['quality_gate']['profile'], 'laminar-channel')
            self.assertEqual(server.call_tool('mesh_audit', dict(args, profile='external-aero-bl'))['error_code'],
                             'mesh_profile_mismatch')
            legacy = RunStore(init_project_run(project, run_id='legacy', decision='old receipt')['run_dir'])
            old, _ = legacy.begin_transaction(layer='mesh', idempotency_key='old', preview_sha256='test', request={})
            old_volume = legacy.run_dir / 'setup' / 'mesh' / method / old['tx_id'] / volume.name
            old_volume.parent.mkdir(parents=True)
            old_volume.write_bytes(volume.read_bytes())
            (old_volume.parent / report.name).write_bytes(report.read_bytes())
            old_quality = {k: v for k, v in quality.items() if k != 'native_ranges_sha256'}
            old_receipt = dict(receipt, tx_id=old['tx_id'], quality=old_quality,
                               mesh_rel_path=old_volume.relative_to(legacy.run_dir).as_posix())
            legacy.finalize_transaction(tx_id=old['tx_id'], status='committed', readback=old_receipt,
                                        boundary_areas=receipt['boundary_areas'])
            missing = server.call_tool('mesh_audit', {'run_dir': str(legacy.run_dir)})['handoff']
            self.assertEqual(missing['verdict'], 'UNKNOWN')
            self.assertIn('native_ranges_sha256', missing['reason'])
            with self.assertRaisesRegex(ValueError, 'native_quality_revalidation_required'):
                selected_mesh(legacy, spec)
            check.write_text(self.check_text + 'Warning: broken mesh')
            self.assertEqual(server.call_tool('mesh_audit', args)['handoff']['verdict'], 'BLOCKED')
            check.unlink()
            self.assertEqual(server.call_tool('mesh_audit', args)['handoff']['verdict'], 'UNKNOWN')
            check.write_text(self.check_text)
            ranges.write_text('{}')
            with self.assertRaisesRegex(ValueError, 'native_quality_changed'):
                resource_envelope([store.run_dir], 3, stage='mesh')
            self.assertEqual(server.call_tool('mesh_audit', args)['handoff']['verdict'], 'BLOCKED')
            with self.assertRaisesRegex(ValueError, 'native_quality_changed'):
                selected_mesh(store, spec)
            ranges.unlink()
            self.assertEqual(server.call_tool('mesh_audit', args)['handoff']['verdict'], 'UNKNOWN')
            with self.assertRaisesRegex(ValueError, 'mesh_evidence_unavailable'):
                selected_mesh(store, spec)
            extra, _ = store.begin_transaction(layer='mesh', idempotency_key='duplicate', preview_sha256='test', request={})
            store.finalize_transaction(tx_id=extra['tx_id'], status='committed', readback=dict(receipt, tx_id=extra['tx_id']))
            self.assertEqual(server.call_tool('mesh_audit', args)['handoff']['reason'], 'one_committed_mesh_required')

    def test_impossible_quality_readings_never_qualify(self):
        metrics = dict(min_cell_volume=1., min_orthogonal_quality=.6, max_skewness=.3, max_aspect_ratio=1.)
        for key, value in (('min_orthogonal_quality', 1.1), ('max_skewness', -.1),
                           ('max_aspect_ratio', .5), ('max_skewness', float('nan'))):
            with self.subTest(metric=key, value=value):
                gate = evaluate_mesh_quality({**metrics, key: value}, profile='laminar-channel')
                self.assertEqual(gate['overall_verdict'], 'UNKNOWN')
                self.assertEqual(gate['invalid_metrics'], [key])
                json.dumps(gate, allow_nan=False)
        metrics.pop('max_aspect_ratio')
        self.assertEqual(evaluate_mesh_quality(metrics, profile='laminar-channel')['missing_metrics'], ['max_aspect_ratio'])
        self.assertEqual(evaluate_mesh_quality(metrics)['missing_metrics'], [])

    def test_missing_and_negative_volumes_and_zero_poly_angle(self):
        metrics=dict(min_orthogonal_quality=.12,max_skewness=0.)
        self.assertEqual(evaluate_mesh_quality(metrics)['overall_verdict'],'UNKNOWN')
        self.assertEqual(evaluate_mesh_quality(dict(metrics,min_cell_volume=-1.))['overall_verdict'],'BLOCKED')
        g=native_gate(dict(metrics,min_cell_volume=.001),'internal-steady-rans',polyhedra=True)
        self.assertAlmostEqual(next(x['observed'] for x in g['checks'] if x['metric']=='max_skewness'),.88)
        self.assertEqual(native_gate(dict(metrics,min_cell_volume=.001,max_skewness=.95),
                         'internal-steady-rans',polyhedra=True)['overall_verdict'],'FAIL')

    def test_single_cell_signed_volume_and_budget(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'mesh.h5'
            with h5py.File(p,'w') as f:
                m=f.create_group('meshes/1')
                m.attrs.update(dimension=3,faceCount=4,cellCount=1,nodeCount=4)
                m['nodes/coords/1']=np.vstack([np.zeros(3),np.eye(3)])
                m['cells/zoneTopology/cellType']=[2]
                for key,v in dict(name=b'skin',id=1,minId=1,maxId=4,c1=0).items():
                    m['faces/zoneTopology/'+key]=[v]
                m.create_dataset('faces/c0/1',data=[1]*4).attrs.update(minId=1,maxId=4)
                g=m.create_group('faces/nodes/1')
                g.attrs.update(minId=1,maxId=4)
                g['nnodes']=[3]*4
                g['nodes']=[1,2,3,1,4,2,2,4,3,3,4,1]
            q=measured_mesh_quality(p,max_cells=1)
            self.assertAlmostEqual(q['volume_m3'],1/6)
            self.assertEqual(q['evidence_source'], 'offline_cff')
            self.assertEqual(q['quality_gate']['missing_metrics'], ['min_orthogonal_quality', 'max_skewness'])
            self.assertEqual(q['quality_gate']['overall_verdict'],'UNKNOWN')
            with self.assertRaisesRegex(ValueError,'cell_budget') as failure:
                measured_mesh_quality(p,max_cells=0)
            self.assertEqual((failure.exception.measured, failure.exception.limit), (1, 0))
            with h5py.File(p,'r+') as f:
                ds=f['meshes/1/faces/nodes/1/nodes']
                ds[:]=ds[:][::-1]
            self.assertEqual(measured_mesh_quality(p)['quality_gate']['overall_verdict'],'BLOCKED')

    def test_shared_height_uses_worst_bound_wall_across_shards(self):
        spec = dict(expanded_boundaries={'blade': {'kind': 'wall', 'zone': 'outer'},
                                         'hub': {'kind': 'wall', 'zone': 'inner'}})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with h5py.File(root/'final.cas.h5', 'w') as f:
                mesh = f.create_group('meshes/1')
                mesh.attrs['faceCount'] = 5
                topo = mesh.create_group('faces/zoneTopology')
                topo['name'] = [b'outer;entry;inner']
                topo['minId'], topo['maxId'] = [4, 3, 1], [5, 3, 2]
                topo['zoneType'], topo['c1'] = [3, 10, 3], [0, 0, 0]
            with h5py.File(root/'final.dat.h5', 'w') as f:
                group = f.create_group('results/1/phase-1/faces/SV_WALL_YPLUS')
                group.create_dataset('1', data=[3., 3.]).attrs.update(minId=4, maxId=5)
                group.create_dataset('2', data=[.6, .8]).attrs.update(minId=1, maxId=2)
            walls = _wall_measurements(root, spec, 2., {}, .003)
            self.assertEqual(walls['hub']['status'], 'hold')
            self.assertEqual(walls['blade']['audit']['summary']['p95'], 3.)
            change = _wall_decision(walls, 40, 1, 100, .003)
            self.assertEqual(change['decision'], 'refine')
            self.assertAlmostEqual(change['proposed_height_m'], .002)
            self.assertEqual(_wall_decision(walls, 40, 0, 100, .003)['reason'], 'no_remaining_remesh_budget')
            self.assertEqual(_wall_decision(walls, 40, 1, 40, .003)['reason'], 'cell_limit_reached')
            with h5py.File(root/'final.dat.h5', 'r+') as f:
                f['results/1/phase-1/faces/SV_WALL_YPLUS/2'][0] = np.nan
            invalid = _wall_measurements(root, spec, 2., {}, .003)
            self.assertEqual(_wall_decision(invalid, 40, 1, 100, .003)['reason'], 'missing_or_invalid_wall_data')

    def test_no_change_does_not_require_a_remesh_budget(self):
        walls = {'insulated': {'status': 'hold', 'height_factor': 1.}}
        result = _wall_decision(walls, 100, 0, 100, .002)
        self.assertEqual(result['status'], 'advisory')
        self.assertEqual(result['decision'], 'hold')
        self.assertFalse(result['requires_new_run'])

    def test_comparison_distinguishes_geometry_from_layer_size(self):
        recipe = dict(first_height_m=.001, selectors={'exit': [{'id': 'a'}]})
        spec = dict(source=dict(dimension=3, kind='cad', sha256='a'*64, coord_unit='mm'),
                    mesh_intent=dict(recipe=recipe), execution={'initialization': 'hybrid'}, physics={},
                    expanded_boundaries={}, materials={}, topology={}, characteristic_length={},
                    acceptance={}, sources={}, observations={})
        basis = _comparison_basis(spec)
        def changed(**kwargs):
            return _comparison_basis(dict(spec, mesh_intent=dict(recipe=dict(recipe, **kwargs))))
        self.assertEqual(basis, changed(first_height_m=.0005))
        self.assertNotEqual(basis, _comparison_basis(dict(spec, source=dict(spec['source'], sha256='b'*64))))
        self.assertNotEqual(basis, changed(selectors={'exit': [{'id': 'b'}]}))
        self.assertNotEqual(basis, _comparison_basis(dict(spec, execution={'initialization': 'standard'})))

    def test_clearance_and_unmatched_history(self):
        design=dict(length_m=1.,density_kg_m3=1.,viscosity_pa_s=1e-5,velocity_m_s=1.,target_yplus=1.,
                    growth=1.2,outer_height_m=.01,max_layers=10)
        self.assertEqual(design_boundary_layer(**design,gap_m=.0001)['status'],'blocked')
        r=design_boundary_layer(**design,gap_m=1.)
        self.assertAlmostEqual(r['total_thickness_m'],r['first_height_m']*sum(1.2**k for k in range(r['layers'])))
        sig=dict(profile_sha256='a',topology='poly',cores=1,equations=['energy'],species=[],precision='double')
        sample=dict(signature=sig,cell_count=100,elapsed_s=3.,disk_bytes=150,peak_sampled_rss_bytes=450)
        self.assertEqual(predict_mesh_resources([sample],dict(sig,cores=2),120)['status'],'unknown')
        result=predict_mesh_resources([sample,dict(sample,disk_bytes=200)],sig,120)
        self.assertEqual(result['observed_rate_envelope']['disk_bytes'],[180.,240.])


from types import SimpleNamespace
from pyfluent_mcp_compat.backends.meshing import declarative_workflow


class _FakeVal:
    def __init__(self, v, allowed=None):
        self._v = v
        self._allowed = list(allowed) if allowed is not None else None

    def get_state(self):
        return self._v

    def set_state(self, v):
        self._v = v

    def allowed_values(self):
        return self._allowed if self._allowed is not None else [self._v]


class TestP3MeshingAndCombustion(unittest.TestCase):
    def test_declarative_workflow_runner_executes_tasks_and_substitutes_source_path(self) -> None:
        executed = []

        class _Task:
            def __init__(self, name):
                self.name = name
                self.state = {}
                self.Arguments = SimpleNamespace(
                    set_state=lambda v: self.state.update(v) if isinstance(v, dict) else None,
                    update_dict=lambda v: self.state.update(v),
                    get_state=lambda: dict(self.state),
                )

            def UpdateChildTasks(self, SetupTypeChanged=False):
                executed.append(("update_children", self.name, SetupTypeChanged))

            def AddChildToTask(self):
                executed.append(("add_child", self.name))

            def InsertCompoundChildTask(self):
                executed.append(("insert_compound", self.name))

            def Execute(self):
                executed.append(("execute", self.name, dict(self.state)))
                return True

        tasks = {
            n: _Task(n)
            for n in (
                "Import CAD and Part Management",
                "Enclose Fluid Regions (Capping)",
                "inlet-1",
                "Generate the Volume Mesh",
            )
        }
        pm_log = []
        session = SimpleNamespace(
            workflow=SimpleNamespace(
                InitializeWorkflow=lambda WorkflowType: executed.append(("init", WorkflowType)),
                TaskObject=tasks,
            ),
            PartManagement=SimpleNamespace(
                InputFileChanged=lambda **kw: pm_log.append(("input", kw)),
                Node={"Meshing Model": SimpleNamespace(Copy=lambda Paths: pm_log.append(("copy", Paths)))},
                ObjectSetting={"DefaultObjectSetting": SimpleNamespace(OneZonePer=_FakeVal("part"))},
            ),
            PMFileManagement=SimpleNamespace(FileManager=SimpleNamespace(LoadFiles=lambda: pm_log.append(("load",)))),
        )
        params = {
            "source_path": "/tmp/sample.fmd",
            "recipe": {
                "workflow_type": "Fault-tolerant Meshing",
                "part_management": {"copy_paths": ["/a/b"], "one_zone_per": "part"},
                "workflow_tasks": [
                    {"task": "Import CAD and Part Management", "args": {"FMDFileName": "$SOURCE_PATH"}},
                    {"task": "Enclose Fluid Regions (Capping)", "args": {"PatchName": "inlet-1"}, "add_child": True, "child_name": "inlet-1", "clear_parent_args": True},
                    {"task": "Generate the Volume Mesh", "args": {"EnableParallel": True}},
                ],
            },
        }
        logs = []
        declarative_workflow(session, params, lambda: None, lambda k, v: logs.append((k, v)))
        expected_path = str(Path("/tmp/sample.fmd"))
        self.assertEqual(executed[0], ("init", "Fault-tolerant Meshing"))
        self.assertEqual(pm_log[0][1]["FilePath"], expected_path)
        self.assertIn(("execute", "Import CAD and Part Management", {"FMDFileName": expected_path}), executed)
        self.assertIn(("execute", "inlet-1", {}), executed)

    def test_live_sp0_regressions_fmd_autofill_and_dead_cad_zones(self) -> None:
        from types import SimpleNamespace
        import h5py
        import numpy as np
        from omp_platform.post.connectivity import face_topology
        from pyfluent_mcp_compat.backends.meshing import declarative_workflow
        from tests.test_b5_stages import RecordingControl

        # 1. Empty FMDFileName in Import CAD and Part Management auto-fills source_path
        recorded = []

        class _Args:
            def __init__(self) -> None:
                self.state = {}
            def set_state(self, val):
                self.state = dict(val)
            def get_state(self):
                return dict(self.state)

        class _Task:
            def __init__(self) -> None:
                self.Arguments = _Args()
            def Execute(self):
                recorded.append(self.Arguments.get_state())
                return True

        session = SimpleNamespace(
            workflow=SimpleNamespace(
                InitializeWorkflow=lambda WorkflowType: None,
                TaskObject={"Import CAD and Part Management": _Task()},
            )
        )
        declarative_workflow(
            session,
            {
                "source_path": "/tmp/dirty.fmd",
                "recipe": {
                    "workflow_type": "Fault-tolerant Meshing",
                    "workflow_tasks": [
                        {"task": "Import CAD and Part Management", "args": {"FMDFileName": "", "FileLoaded": "yes"}}
                    ],
                },
            },
            lambda: None,
            lambda k, v: None,
        )
        self.assertEqual(recorded[0]["FMDFileName"], str(Path("/tmp/dirty.fmd")))

        # 3. Dead CAD face zone (zoneType=40, c0=0, c1=0) accepted, while active zone with c0=0 fails closed
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "dead_zone.cas.h5"
            with h5py.File(p, "w") as h5:
                m = h5.create_group("meshes/1")
                m.attrs["dimension"] = np.int32(3)
                m.attrs["nodeCount"] = np.uint64(4)
                m.attrs["faceCount"] = np.uint64(5)
                m.attrs["cellCount"] = np.uint64(1)
                c = m.create_dataset("nodes/coords/1", data=np.array([[0,0,0],[1,0,0],[0,1,0],[0,0,1]], dtype=float))
                c.attrs["minId"], c.attrs["maxId"] = np.uint64(1), np.uint64(4)
                ft = m.create_group("faces/zoneTopology")
                ft.create_dataset("name", data=np.array(["origin-dead;wall-a"], dtype="S32"))
                ft.create_dataset("id", data=np.array([10, 11], dtype=np.int32))
                ft.create_dataset("zoneType", data=np.array([40, 3], dtype=np.int32))
                ft.create_dataset("minId", data=np.array([1, 2], dtype=np.uint64))
                ft.create_dataset("maxId", data=np.array([1, 5], dtype=np.uint64))
                ft.create_dataset("c0", data=np.array([0, 1], dtype=np.int32))
                ft.create_dataset("c1", data=np.array([0, 0], dtype=np.int32))
                c0 = m.create_dataset("faces/c0/1", data=np.array([1, 1, 1, 1], dtype=np.int32))
                c0.attrs["minId"], c0.attrs["maxId"] = np.uint64(2), np.uint64(5)
                fn = m.create_group("faces/nodes/1")
                fn.attrs["minId"], fn.attrs["maxId"] = np.uint64(1), np.uint64(5)
                fn.create_dataset("nnodes", data=np.array([3, 3, 3, 3, 3], dtype=np.int32))
                fn.create_dataset("nodes", data=np.array([1,2,3, 1,3,2, 1,2,4, 2,3,4, 3,1,4], dtype=np.int32))
                pts, faces, zones, owners, others = face_topology(m)
                self.assertEqual(owners[0], -1)
                self.assertTrue((owners[1:] == 0).all())
                # Corrupting zoneType from 40 -> 3 with c0=0 must fail closed
                ft["zoneType"][:] = np.array([3, 3], dtype=np.int32)
                with self.assertRaisesRegex(ValueError, "Missing or extraneous adjacency"):
                    face_topology(m)
