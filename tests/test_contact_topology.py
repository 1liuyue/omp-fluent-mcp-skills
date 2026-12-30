"""Small independent CFF meshes: identity must not depend on generated names or areas."""
from pathlib import Path
import tempfile
import unittest

import h5py
import numpy as np

from omp_platform.post.connectivity import zone_face_areas
from omp_platform.post.conservation import interface_side_temperatures, check_face_heat
from omp_platform.post.connectivity import zone_ranges, zone_table
from omp_platform.post.contact import Contact, resolve_contacts


def contact_topology(path, source, topology):
    with h5py.File(path, "r") as case:
        mesh = case["meshes/1"]
        faces = zone_table(mesh, "faces", ("id", "zoneType", "c0", "c1", "shadowZoneId"))
        cells = zone_table(mesh, "cells", ("id",))
        spans = zone_ranges(mesh)
        contacts = [
            Contact(name, *face["zones"], *(cells[topology["regions"][r]["zone"]]["id"] for r in face["regions"]),
                    "conformal" if face["conformal"] else "nonconformal")
            for name, face in topology["interfaces"].items()
        ]
        walls, _ = resolve_contacts(mesh, faces, spans, contacts, source["planar_depth_m"],
                                    expected=topology.get("interface_walls"))
        return cells, walls, spans


class MultiContact(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.case = Path(tmp.name) / 'mesh.h5'
        self.data = Path(tmp.name) / 'fields.h5'
        self.source = dict(dimension=2, planar_depth_m=1.)
        self.settings = dict(regions={"a": {"zone": "one"}, "b": {"zone": "two"}}, interfaces={})
        for role, first, last in (('left', 's1', 's2'), ('right', 's3', 's4')):
            self.settings["interfaces"][role] = dict(kind="thermal-contact", regions=["a", "b"],
                                                      zones=[first, last], conformal=False)
        with h5py.File(self.case, 'w') as f:
            mesh = f.create_group('meshes/1')
            mesh.attrs.update(dimension=2, cellCount=2, faceCount=16)
            cells = mesh.create_group('cells/zoneTopology')
            cells['name'], cells['id'], cells['zoneType'] = [b'one;two'], [7, 19], [17, 17]
            cells['minId'] = cells['maxId'] = [1, 2]
            t = mesh.create_group('faces/zoneTopology')
            t['name'] = [b'v;w;x;y;s1;s2;s3;s4']
            t['id'] = [31, 32, 33, 34, 41, 42, 43, 44]
            t['zoneType'] = [3]*4 + [24]*4
            t['c0'] = [19, 7, 7, 19, 7, 19, 7, 19]
            t['c1'] = [7, 19, 19, 7, 0, 0, 0, 0]
            t['shadowZoneId'] = [33, 34, 31, 32, 0, 0, 0, 0]
            t['minId'], t['maxId'] = np.arange(1, 17, 2), np.arange(2, 17, 2)
            nci = mesh.create_group('faces/interface')
            nci['nciTopology'] = [[33,5,6,0,0], [32,3,4,0,0], [31,1,2,0,0], [34,7,8,0,0]]
            for zid, p0, p1 in [(31, 15, 13), (32, 9, 11), (33, 13, 15), (34, 11, 9)]:
                wall = nci.create_group(str(zid))
                wall['pf0'], wall['pf1'] = [p0+1, p0], [p1+1, p1]
                wall['area'] = [[0., .75], [0., .25]]
            nodes = mesh.create_group('faces/nodes/1')
            nodes.attrs.update(minId=1, maxId=16)
            nodes['nnodes'] = [0]*8 + [2]*8
            nodes['nodes'] = [1, 2, 2, 3]*4
            mesh['nodes/coords/1'] = [[0., 0.], [.25, 0.], [1., 0.]]
        with h5py.File(self.data, 'w') as f:
            fields = f.create_group('results/1/phase-1/faces')
            for field, values in [('SV_T', [300., 300., 320., 324., 310., 318., 299., 299.]),
                                  ('SV_HEAT_FLUX', [2., 1., -4., -1., -2., -1., 4., 1.])]:
                fields.create_dataset(field+'/1', data=values[3:]).attrs.update(minId=4, maxId=8)
                fields.create_dataset(field+'/2', data=values[:3]).attrs.update(minId=1, maxId=3)

    def test_equal_area_unordered_same_region_pairs_keep_their_own_flux_and_temperature(self):
        _, walls, spans = contact_topology(self.case, self.source, self.settings)
        self.assertEqual([(walls[r]['a'], walls[r]['b']) for r in ('left', 'right')], [('w', 'y'), ('x', 'v')])
        cfg = dict(self.settings, interface_walls=walls)
        with h5py.File(self.case) as f:
            mesh = f['meshes/1']
            readings = interface_side_temperatures(mesh, spans, self.data, cfg)
            self.assertEqual(readings['left']['jump_a_minus_b_k'], 22.)
            self.assertEqual(readings['right']['jump_a_minus_b_k'], 12.)
            sample = dict(boundaries={}, interfaces={'left': dict(a=-5., b=5.), 'right': dict(a=-3., b=3.)})
            self.assertEqual(check_face_heat(spans, self.data, cfg, sample), {'w': -5., 'y': 5., 'x': -3., 'v': 3.})
            cfg['interface_walls'] = {'left': walls['right'], 'right': walls['left']}
            with self.assertRaisesRegex(ValueError, 'invalid_contact_binding'):
                interface_side_temperatures(mesh, spans, self.data, cfg)
        with self.assertRaisesRegex(ValueError, 'invalid_contact_binding'):
            contact_topology(self.case, self.source, dict(self.settings, interface_walls=cfg['interface_walls']))

    def test_parent_identity_is_required_even_when_both_areas_match(self):
        for key, bad, reason in [('pf0', [10, 13], 'mixed_nci_parent_zones'),
                                 ('pf0', [10, 10], 'incomplete_nci_parent_coverage'),
                                 ('pf1', [15, 16], 'nonconformal_pair_missing'),
                                 ('pf0', None, 'missing_nci_parents')]:
            with self.subTest(bad=bad):
                with h5py.File(self.case, 'r+') as f:
                    group = f['meshes/1/faces/interface/32']
                    group['pf0'][:] = [10, 9]
                    group['pf1'][:] = [12, 11]
                    if bad is None:
                        del group[key]
                    else:
                        group[key][:] = bad
                with self.assertRaisesRegex(ValueError, reason):
                    contact_topology(self.case, self.source, self.settings)

    def test_duplicate_pair_and_partial_overlap_are_not_resolved_by_order(self):
        with h5py.File(self.case, 'r+') as f:
            group = f['meshes/1/faces/interface/32']
            group['pf0'][:], group['pf1'][:] = [14, 13], [16, 15]
        with self.assertRaisesRegex(ValueError, 'nonconformal_pair_ambiguous'):
            contact_topology(self.case, self.source, self.settings)
        with h5py.File(self.case, 'r+') as f:
            nci = f['meshes/1/faces/interface']
            nci['32/pf0'][:], nci['32/pf1'][:] = [10, 9], [12, 11]
            for key in ('32', '34'):
                nci[key+'/area'][0] = [0., .5]
        with self.assertRaisesRegex(ValueError, 'nonconformal_partial_overlap'):
            contact_topology(self.case, self.source, self.settings)


class PolygonAreas(unittest.TestCase):
    def test_3d_mixed_winding_sparse_selection_and_reordered_shards(self):
        with tempfile.TemporaryDirectory() as tmp, h5py.File(Path(tmp)/'faces.h5', 'w') as mesh:
            mesh.attrs.update(dimension=3, faceCount=5, nodeCount=6)
            t = mesh.create_group('faces/zoneTopology')
            t['name'] = [b'last;first;skip']
            t['minId'], t['maxId'], t['c1'] = [5, 1, 4], [5, 3, 4], [0, 0, 0]
            for key, start, sizes, ids in [('z', 1, [3, 4], [1, 2, 3, 4, 3, 2, 1]),
                                           ('a', 3, [5, 3, 3], [1, 2, 3, 5, 4, 1, 2, 4, 1, 6, 2])]:
                nodes = mesh.create_group('faces/nodes/'+key)
                nodes.attrs.update(minId=start, maxId=start+len(sizes)-1)
                nodes['nnodes'], nodes['nodes'] = sizes, ids
            coords = np.array([[0.,0.,0.], [2.,0.,0.], [2.,2.,0.], [0.,2.,0.], [1.,1.,0.], [0.,0.,5.]]) + 1.e9
            mesh.create_dataset('nodes/coords/9', data=coords[:2]).attrs.update(minId=1, maxId=2)
            mesh.create_dataset('nodes/coords/1', data=coords[2:]).attrs.update(minId=3, maxId=6)
            areas = zone_face_areas(mesh, ['last', 'first'], depth_m=7.)
            np.testing.assert_allclose(areas['first'], [2., 4., 3.])
            np.testing.assert_allclose(areas['last'], [5.])
            mesh['faces/nodes/a/nodes'][-1] = 7
            with self.assertRaisesRegex(ValueError, 'index out of range'):
                zone_face_areas(mesh, ['last'])

    def test_2d_crosses_coordinate_tiles_and_face_blocks(self):
        with tempfile.TemporaryDirectory() as tmp, h5py.File(Path(tmp)/'faces.h5', 'w') as mesh:
            count = 35001
            mesh.attrs.update(dimension=2, faceCount=count, nodeCount=count+1)
            t = mesh.create_group('faces/zoneTopology')
            t['name'] = [b'a;b']
            t['minId'], t['maxId'], t['c1'] = [1, 21000], [20999, count], [0, 0]
            nodes = mesh.create_group('faces/nodes/1')
            nodes.attrs.update(minId=1, maxId=count)
            nodes['nnodes'] = np.full(count, 2, dtype='i2')
            ids = np.arange(1, count + 1)
            nodes['nodes'] = np.column_stack((ids, ids + 1)).ravel()
            mesh['nodes/coords/1'] = np.column_stack((np.arange(count+1, dtype=float)**2, np.zeros(count+1)))
            areas = zone_face_areas(mesh, ['b', 'a'], depth_m=.5)
            np.testing.assert_allclose(np.concatenate([areas['a'], areas['b']]), ids - .5)
            nodes['nnodes'][-1] = 1
            with self.assertRaisesRegex(ValueError, 'node loop'):
                zone_face_areas(mesh, ['b'])


from omp_platform.post.cff_pair import _regional_fields


class RegionalSetup(unittest.TestCase):
    def test_face_areas_support_pure_nci_zone_query(self):
        from omp_platform.post.connectivity import zone_face_areas
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'nci.cas.h5'
            with h5py.File(path, 'w') as f:
                mesh = f.create_group('meshes/1')
                mesh.attrs.update(faceCount=3, cellCount=2, dimension=2)
                t = mesh.create_group('faces/zoneTopology')
                t['name'] = [b'nci_pair;outer']
                t['minId'], t['maxId'], t['c1'] = [1, 3], [2, 3], [2, 0]
                ng = mesh.create_group('faces/nodes').create_group('1')
                ng['nnodes'] = [0, 0, 2]
                ng['nodes'] = [1, 3]
                ng.attrs.update(minId=1, maxId=3)
                it = mesh.create_group('faces/interface')
                it['nciTopology'] = [[7, 1, 2, 0, 0]]
                zg = it.create_group('7')
                zg['area'] = [[0., -0.5], [0., -1.5]]
                cds = mesh.create_group('nodes/coords').create_dataset('1', data=[[0., 0.], [1., 0.], [0., 1.]])
                cds.attrs.update(minId=1, maxId=3)
            with h5py.File(path) as f:
                only = zone_face_areas(f['meshes/1'], ['nci_pair'])
                both = zone_face_areas(f['meshes/1'], ['nci_pair', 'outer'])
            self.assertAlmostEqual(float(only['nci_pair'].sum()), 2.0)
            self.assertEqual(len(only['nci_pair']), 2)
            self.assertAlmostEqual(float(both['outer'][0]), 1.0)


class RegionalSolve(unittest.TestCase):
    def test_interleaved_solid_fluid_cell_spans_and_partial_fields(self):
        with tempfile.TemporaryDirectory() as tmp, h5py.File(Path(tmp)/'data.h5','w') as h:
            mesh = h.create_group('mesh')
            topo = mesh.create_group('cells/zoneTopology')
            topo['name'] = [b'hot-cells;cell-1;cold-cells']
            topo['minId'] = [4,2,1]
            topo['maxId'] = [4,3,1]
            cells = h.create_group('cells')
            cells.create_dataset('SV_T/1', data=[315., 317.]).attrs.update(minId=3,maxId=4)
            cells.create_dataset('SV_T/2', data=[298., 307.]).attrs.update(minId=1,maxId=2)
            for field in ('SV_U','SV_V','SV_W','SV_P'):
                for i in (1,4):
                    cells.create_dataset(f'{field}/{i}', data=[.4]).attrs.update(minId=i,maxId=i)
            self.spec = dict(region_bindings=dict(hot='hot-cells', body='cell-1', cold='cold-cells'),
                             regions=dict(hot=dict(kind='fluid'), body=dict(kind='solid'), cold=dict(kind='fluid')),
                             physics=dict(energy=True, turbulence='laminar'))
            pair = _regional_fields(mesh, cells, self.spec, 4, 3)
            self.assertEqual(pair['regions']['body']['max_k'], 315.)
            self.assertEqual(pair['regions']['hot']['min_k'], 317.)
            del cells['SV_P/4']
            with self.assertRaisesRegex(ValueError, 'missing_fluid_cells'):
                _regional_fields(mesh, cells, self.spec, 4, 3)
