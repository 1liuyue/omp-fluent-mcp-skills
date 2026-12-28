"""Topology, native inventory and paired spatial measurements, without a solver."""
from copy import deepcopy
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from omp_platform.meshing.gmsh_volume import transition_width, _FACES
from omp_platform.meshing.tetra_cavity import _insert, _shell, _valid, repair, search_target
from omp_platform.meshing.tetra_quality import _constraints, _safe_move, volume_ratio
from omp_platform.post.local_sizing import (
    _Topology, _compare, _fingerprint, _measure, _partition, assess_pair,
)


def bipyramid(n):
    ring = [[np.cos(t), np.sin(t), 0.] for t in np.arange(n) * 2*np.pi/n]
    xyz = np.array([[0.,0.,-2.],[0.,0.,2.],*ring])
    cells = np.array([[0,1,i+2,2+(i+1)%n] for i in range(n)])
    return xyz, cells


class CoreRepair(TestCase):
    def test_constrained_move_recovers_improvement_after_unbounded_maximin_harms_neighbour(self):
        # Moving straight along x improves the minimum but degrades cell 2.
        # Combining x and y admits a safe improvement instead.
        def quality(delta):
            x,y = delta
            return np.array([.06+x, .14-x+.2*y, .24-y])
        base = quality((0,0))
        delta = _safe_move(quality,base,.16,2)
        self.assertIsNotNone(delta)
        self.assertGreater(quality(delta)[0],.072)
        self.assertTrue(np.all(quality(delta) >= np.minimum(base,.16)-1.e-12))
        self.assertEqual(quality((0,0))[1],.14)

    def test_unchanged_weak_neighbour_can_stay_on_its_exact_floor(self):
        def quality(delta):
            return np.array([.05+.5*delta[0],.19-.3*delta[0],.15])
        move = _safe_move(quality,quality([0.]),.16,2)
        self.assertIsNotNone(move)
        self.assertAlmostEqual(move[0],.1,places=5)
        self.assertGreaterEqual(quality(move)[1],.16-1.e-12)
        self.assertEqual(quality(move)[2],.15)

    def test_impossible_move_cannot_trade_one_weak_cell_for_another(self):
        def quality(delta):
            return np.array([.05+delta[0], .14-delta[0]])
        self.assertIsNone(_safe_move(quality,quality([0.]),.16,2))
        self.assertIsNone(_safe_move(lambda x: np.zeros(2),quality([0.]),.16,3))

    def test_interior_translation_keeps_faces_and_increases_minimum(self):
        xyz, cells = bipyramid(4)
        a = xyz[cells[0]]
        p = a.mean(axis=0)
        p += .9*(a[0]-p)
        patch = np.repeat(a[None,:,:],4,axis=0)
        def quality(delta):
            patch[np.arange(4),np.arange(4)] = p + delta
            return volume_ratio(patch)
        base = quality(np.zeros(3))
        proposal = _safe_move(quality,base,.16,3)
        self.assertIsNotNone(proposal)
        self.assertTrue(np.all(quality(proposal) >= np.minimum(base,.16)-1.e-12))
        self.assertGreater(quality(proposal).min(),base.min()+1.e-6)

    def test_network_inventory_checks_each_zone_bounds_volume_and_partitions(self):
        from omp_platform.meshing.network_exterior import check_inventory
        xyz = np.array([[0.,0.,0.],[1.,1.,1.]])
        grid = dict(geometry=dict(ports=dict(inlet=dict(kind="velocity-inlet"))),
                    cell_count=3,tets=2,prisms=1)
        groups = dict(walls=[1,2,3,4,5,6,7],inlet=[8,9])
        def row(kind,n):
            return dict(kind=kind,count=n,partitions=[1,n-1])
        inventory = dict(cells=dict(passage=row("fluid",3)),bounds_m=xyz.tolist(),total_volume_m3=.9,
                         faces=dict(walls=row("wall",7),inlet=row("velocity-inlet",2),interior=row("interior",2)))
        check_inventory(inventory,2,xyz,groups,grid,.9)
        for edit in (lambda d:d.update(bounds_m=[0,1]),lambda d:d.update(total_volume_m3=1.),
                     lambda d:d["cells"]["passage"].update(partitions=[0,3]),
                     lambda d:d["faces"]["walls"].update(kind="pressure-outlet"),
                     lambda d:d["faces"]["interior"].update(count=4,partitions=[1,3])):
            altered = deepcopy(inventory)
            edit(altered)
            with self.assertRaises(ValueError):
                check_inventory(altered,2,xyz,groups,grid,.9)
        with self.assertRaises(ValueError):
            check_inventory(inventory,True,xyz,groups,grid,.9)

    def test_closed_edge_swaps_keep_oriented_boundary_and_open_edges_are_untouched(self):
        for n in (3,4):
            xyz, cells = bipyramid(n)
            before = deepcopy(cells)
            new, changed, counts = repair(xyz, cells, .16, 1)
            self.assertLess(volume_ratio(xyz[cells]).min(),.16)
            self.assertTrue(np.array_equal(before,cells))
            self.assertTrue(np.array_equal(xyz,new))
            self.assertEqual(counts,dict(swaps=1,inserted=0))
            self.assertEqual(len(changed),2*(n-2))
            self.assertEqual(_shell(cells),_shell(changed))
            self.assertGreaterEqual(volume_ratio(new[changed]).min(),.16)
            self.assertFalse(_valid(new,cells,changed[:1],.16))
            self.assertFalse(_valid(new,cells,np.vstack([changed,changed[0]]),.16))
            with self.assertRaisesRegex(ValueError,"nonpositive"):
                repair(xyz,cells[:,[1,0,2,3]],.16,1)
        xyz, cells = bipyramid(3)
        for initial, budget in ((cells[:2],1),(cells,0)):
            self.assertTrue(np.array_equal(repair(xyz,initial,.16,budget)[1],initial))

    def test_exported_ratio_controls_even_if_in_memory_value_was_above_limit(self):
        from omp_platform.meshing.network_exterior import _core_minimum
        xyz = np.vstack([np.zeros(3),np.eye(3)])
        cells = np.array([[0,1,2,3]])
        grid = dict(tets=1,core_quality=dict(target=.16,min_after=.1600000000000001,below_target_after=0))
        with patch("omp_platform.meshing.gmsh_regional._equivolume_ratio",
                   return_value=np.array([np.nextafter(.16,0.)])):
            with self.assertRaisesRegex(ValueError,"unresolved_core_quality"):
                _core_minimum(xyz,cells,grid)
        grid["core_repair"] = dict(grid["core_quality"],min_after=volume_ratio(xyz[cells])[0])
        self.assertGreater(_core_minimum(xyz,cells,grid),.16)
        grid["core_repair"]["below_target_after"] = False
        with self.assertRaisesRegex(ValueError,"unresolved_core_quality"):
            _core_minimum(xyz,cells,grid)

    def test_cavity_expands_at_most_three_times_and_never_past_128_cells(self):
        # Exercise the expansion policy separately from orientation and
        # volume checks, which are covered on the physical cavities below.
        vertices,cells = bipyramid(5)
        cells = np.tile(cells,(27,1))
        def attempt(initial,needed):
            ring = set(range(initial))
            visited = []
            def shell(subset):
                visited.append(len(subset))
                return {(1,2,3):(1,2,3)}
            def scores(points):
                return np.array([.2 if visited[-1] >= needed else .05])
            def neighbours(face):
                return {visited[-1]}
            with patch("omp_platform.meshing.tetra_cavity._shell",side_effect=shell), \
                 patch("omp_platform.meshing.tetra_cavity.volume_ratio",side_effect=scores), \
                 patch("omp_platform.meshing.tetra_cavity.minimize") as solver:
                solver.return_value.success = False
                result = _insert(vertices,cells,ring,(0,1),neighbours,.16)
            return visited,result
        seen,solved = attempt(125,128)
        self.assertEqual(seen,[125,126,127,128])
        self.assertEqual(len(solved[0]),128)
        self.assertEqual(attempt(1,5),([1,2,3,4],None))
        self.assertEqual(attempt(127,129),([127,128],None))

    def test_export_margin_does_not_redefine_quality_target(self):
        record = dict(target=.16,min_after=.16000000000000004,below_target_after=0)
        self.assertLess(record["min_after"],search_target(record))
        self.assertEqual(record["target"],.16)
        self.assertLessEqual(search_target(record),.160000002)

    def test_one_interior_point_requires_growth_budget_and_preserves_shell(self):
        xyz, cells = bipyramid(5)
        self.assertTrue(np.array_equal(repair(xyz,cells,.16,1)[1],cells))
        # Disjoint well-shaped elements provide a 1% growth allowance.
        others = np.arange(500*4).reshape(-1,4) + len(xyz)
        sample = np.vstack([np.zeros(3),np.eye(3)])
        xyz = np.vstack([xyz,*[sample + n*4 for n in range(1,501)]])
        cells = np.vstack([cells,others])
        new, changed, counts = repair(xyz,cells,.16,1)
        self.assertEqual(counts,dict(swaps=0,inserted=1))
        self.assertEqual(_shell(cells),_shell(changed))
        self.assertTrue(np.array_equal(xyz,new[:-1]))
        self.assertLessEqual(len(changed),1.01*len(cells))
        self.assertGreaterEqual(volume_ratio(new[changed]).min(),.16)

    def test_nonparallel_caps_sharing_a_role_use_their_own_normals(self):
        class Mesh:
            def getNodes(self, dim, tag, includeBoundary, returnParametricCoord):
                return ([tag,3,4] if includeBoundary else [tag]), None, None
            def getElementsByType(self, kind, tag=None):
                return None, np.array([tag,3,4] if kind == 2 else [kind])
        normals = {1:[1.,0.,0.],2:[0.,0.,1.]}
        locked, planes, incident = _constraints(Mesh(), normals, dict(exit=[1,2]))
        self.assertEqual(locked,{3,4,6,7})
        for node in normals:
            np.testing.assert_array_equal(planes[node],normals[node])
            self.assertEqual(incident[node].tolist(),[[node,3,4]])
        with self.assertRaisesRegex(ValueError,"invalid_cap_normal"):
            _constraints(Mesh(),{1:[2.,0.,0.]},dict(exit=[1]))


class LocalMeasurement(TestCase):
    def test_mesh_reader_requires_oriented_closed_tetrahedra_and_nonempty_samples(self):
        points = np.vstack([np.zeros(3),np.eye(3)])
        for bad in (None,"missing","reversed"):
            t = _Topology(["2"])
            for i, face in enumerate(_FACES[4]):
                if bad == "missing" and i == 0:
                    continue
                nodes = [k+1 for k in face]
                t.face(10,nodes[::-1] if bad == "reversed" and i == 1 else nodes,1,0)
            if bad:
                with self.assertRaises(ValueError):
                    t.core(points)
            else:
                cells,pairs = t.core(points)
                self.assertEqual(cells.tolist(),[[0,1,2,3]])
                ball = dict(center_m=[0.,0.,0.],radius_m=1.,size_m=.25)
                self.assertEqual(transition_width(ball,2.),.5)
                with self.assertRaisesRegex(ValueError,"missing_transition"):
                    _measure(points,cells,pairs,ball,np.ones(3),.5,3)

    def test_surface_comparison_ignores_numbering_but_not_position_or_connectivity(self):
        pts = np.vstack([np.zeros(3),np.eye(3)])
        original = _fingerprint(pts,[[1,2,3],[1,2,3,4]])
        self.assertEqual(original,_fingerprint(pts[::-1],[[3,4,1,2],[2,3,4]]))
        self.assertNotEqual(original,_fingerprint(pts,[[1,2,3],[1,2,4,3]]))
        self.assertNotEqual(original,_fingerprint(pts+1.e-9,[[1,2,3],[1,2,3,4]]))

    def test_failed_partition_or_wrong_plan_is_not_evidence(self):
        record = dict(count=6,kind="fluid",partitions=[1,2,2,1])
        _partition(dict(p=record),dict(p=("fluid",6)),4)
        for parts in ([1,2,2], [True,2,2,1], [1,2,1,1], [-1,3,3,1]):
            with self.assertRaises(ValueError):
                _partition(dict(p=dict(record,partitions=parts)),dict(p=("fluid",6)),4)
        with self.assertRaisesRegex(ValueError,"commitment_mismatch"):
            assess_pair([],Path(__file__),"0"*64)

    def test_figure_uses_independent_edges_and_centroids(self):
        from scripts.plot_local_sizing import REGIONS, measurements
        rows = {zone:dict(centroids=5,edges=10,edge_median_m=.0015,min_volume_ratio=.3) for zone in REGIONS}
        data = {name:dict(regions=rows,mesh_sha256=name) for name in ("baseline","refined")}
        self.assertEqual(list(measurements(data,"size"))[0],("baseline","ball",1.5,10,"baseline"))
        self.assertEqual(list(measurements(data,"quality"))[-1],("refined","downstream",.3,5,"refined"))
        for edit in (dict(edges=0),dict(edge_median_m=float("nan"))):
            rows["transition"] = dict(rows["ball"],**edit)
            with self.assertRaisesRegex(ValueError,"invalid_local"):
                list(measurements(data,"size"))

    def test_more_nodes_or_unchanged_combined_far_field_do_not_suffice(self):
        screen = dict(paired_geometry_tolerance=.002, min_ball_edge_ratio=1.3,
                      centroid_count_ratio_greater_than=1, max_far_change=.1)
        base = dict(boundary_sha256={"wall":"a"},prism_face_sha256={"tri":"b"},
                    exterior=dict(volume_m3=1.,port_areas={"in":dict(area_m2=1.)}),
                    regions={k:dict(edge_median_m=1.,centroids=10)
                             for k in ("ball","far","upstream","downstream")})
        local = deepcopy(base)
        local["regions"]["ball"].update(centroids=20,edge_median_m=.5)
        self.assertEqual(_compare(base,local,screen)["ball_edge_ratio"],2)
        for name, change in (("upstream",dict(edge_median_m=1.11)), ("downstream",dict(edge_median_m=.88)),
                             ("ball",dict(centroids=10)), ("ball",dict(edge_median_m=.8))):
            trial = deepcopy(local)
            trial["regions"][name].update(change)
            with self.assertRaisesRegex(ValueError,"insufficient_or_nonlocal"):
                _compare(base,trial,screen)
        for prop in ("boundary_sha256","prism_face_sha256"):
            with self.assertRaisesRegex(ValueError,"mixed_boundary"):
                _compare(base,dict(local,**{prop:{}}),screen)
