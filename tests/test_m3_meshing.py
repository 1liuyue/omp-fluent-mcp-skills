"""Failure and transfer cases for the mesh handoff, without a license or local projects."""
import math
from pathlib import Path
import tempfile
import unittest

import h5py
import numpy as np

from omp_platform.geometry.features import match_faces
from omp_platform.meshing import evaluate_mesh_quality, measured_mesh_quality
from omp_platform.meshing.binding import check_binding
from omp_platform.meshing.feedback import design_boundary_layer, predict_mesh_resources
from omp_platform.meshing.quality import native_gate
from omp_platform.tx import compile_transaction_plan
from omp_platform.tx.simulation_spec import normalize_project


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
        plan=dict(method='fluent-watertight-polyhexcore',profile='internal-steady-rans',max_cells=10000,
                  min_size_m=.0001,max_size_m=.001,layers=4,first_height_m=.0001,growth=1.15,
                  remaining_wall='shell',selectors={'feed':[dict(normal=[1,0,0])]},tolerance=.01)
        raw=dict(schema_version=2,confirmed=True,origin='test',resources=dict(max_cores=1,max_ram_gb=1.,max_wall_seconds=30,min_free_disk_gb=1.),
                 physics=dict(time_mode='steady',solver='pressure-based',turbulence='laminar',energy=False),
                 regions={'flow':'gas'},materials={'gas':dict(name='air',density_kg_m3=1.,viscosity_pa_s=.001)},
                 characteristic_length=dict(value=1.,unit='m',confirmed=True,origin='test'),
                 acceptance=dict(mass_balance_rel_tol=.001),
                 mesh=plan,source=dict(kind='step',dimension=3,rel_path='inputs/geometry/part.stp',
                  coord_unit='m',sha256='b'*64),boundaries={'feed':dict(kind='velocity-inlet',zone='p1'),
                                                        'shell':dict(kind='wall',zone='skin')})
        spec,physical=normalize_project(raw)
        with self.assertRaises(ValueError):
            compile_transaction_plan(spec,{'load_source':True},registered_source='part.stp')
        with self.assertRaises(ValueError):
            compile_transaction_plan(spec,{'build_mesh':True},registered_source='part.stp',boundary_areas={'p1':3})
        for bad in (dict(selectors={}),dict(first_height_m=float('inf')),dict(max_cells=-1),dict(growth=1.),
                    dict(method='external-mesh-import')):
            with self.assertRaises(ValueError):
                normalize_project(dict(raw,mesh=dict(plan,**bad)))
        self.assertEqual(normalize_project(dict(raw,mesh=dict(plan,layers=8)))[1],physical)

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
            self.assertEqual(q['quality_gate']['overall_verdict'],'UNKNOWN')
            with self.assertRaisesRegex(ValueError,'cell_budget'):
                measured_mesh_quality(p,max_cells=0)
            with h5py.File(p,'r+') as f:
                ds=f['meshes/1/faces/nodes/1/nodes']
                ds[:]=ds[:][::-1]
            self.assertEqual(measured_mesh_quality(p)['quality_gate']['overall_verdict'],'BLOCKED')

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
