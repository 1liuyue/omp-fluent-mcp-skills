"""Round multi-port passages, native partitions and independent far-field samples."""
from copy import deepcopy
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import unittest

import numpy as np

from omp_platform.meshing.gmsh_volume import _rim_transition, _size_caps, transition_width
from omp_platform.post.local_geometry import branch_masks, passage
from omp_platform.post.local_sizing import _compare, _partition
from scripts.plot_local_sizing import branch_panels


PLAN = Path(__file__).resolve().parents[1]/"benchmarks/regression/local-sizing/manifold.json"


def manifest():
    return json.loads(PLAN.read_bytes())


def passage_for(plan):
    return passage(plan, transition_width(plan["local"][0], plan["controls"]["max_size_m"]))


class RimSizing(unittest.TestCase):
    def test_round_rotated_rims_exclude_slots_sparse_caps_and_irregular_centers(self):
        theta = np.arange(32)*math.pi/16
        circle = np.column_stack((np.sin(theta), np.cos(theta), np.zeros_like(theta)))
        ring = circle @ np.array([[1,2,2],[2,1,-2],[-2,2,-1]])/3 + [3,4,5]
        fit = _rim_transition(ring, .2, .6)
        np.testing.assert_allclose([fit[k+"Center"] for k in "XYZ"], [3,4,5])
        self.assertAlmostEqual(fit["Radius"], 1.)
        self.assertAlmostEqual(fit["Thickness"], 1.2)
        self.assertIsNone(_rim_transition(ring, .4, .6))
        for other in (circle[::8], circle*[1,.1,1], np.vstack([circle,[0,0,0]])):
            self.assertIsNone(_rim_transition(other, .2, .6))
        with self.assertRaisesRegex(ValueError, "invalid_cap_rim"):
            _rim_transition(ring*math.nan, .2, .6)

    @unittest.skipUnless(importlib.util.find_spec("gmsh"), "Gmsh unavailable")
    def test_grade_actual_lid_with_preserved_background_field(self):
        import gmsh
        gmsh.initialize(readConfigFiles=False, interruptible=False)
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            m = gmsh.model
            m.add("circle")
            cap = m.occ.addDisk(3,4,5,1,1)
            m.occ.synchronize()
            edge, = m.getBoundary([(2,cap)], oriented=False)
            m.mesh.setTransfiniteCurve(edge[1], 33)
            m.mesh.generate(1)
            fields = [m.mesh.field.add("MathEval")]
            m.mesh.field.setString(fields[0],"F","0.5")
            size, = _size_caps(m, [cap], dict(min_size_m=.1,max_size_m=.6), fields)
            self.assertAlmostEqual(size, 2*math.sin(math.pi/32))
            self.assertEqual([m.mesh.field.getType(i) for i in fields], ["MathEval","Restrict","Ball"])
            self.assertAlmostEqual(m.mesh.field.getNumber(fields[-1],"VIn"), size)
            self.assertAlmostEqual(m.mesh.field.getNumber(fields[-1],"Radius"), 1.)
            tag, = [i for i in m.mesh.field.list() if m.mesh.field.getType(i) == "Min"]
            np.testing.assert_array_equal(m.mesh.field.getNumbers(tag,"FieldsList"),fields)
        finally:
            gmsh.finalize()


class BranchGeometry(unittest.TestCase):
    def test_registered_oblique_inlet_and_outlet_samples_have_unique_membership(self):
        self.assertEqual(hashlib.sha256(PLAN.read_bytes()).hexdigest(),
                         "9da3600b00127bba2fdf9b0a78b7c01dba01075df4c33ad8a9948f2552bf7fd1")
        plan = manifest()
        geo = passage_for(plan)
        self.assertEqual(len(geo.branches),4)
        points = np.array([b.end for b in geo.branches.values()] + [geo.origin])
        far = np.array([True]*4+[False])
        masks = branch_masks(points,far,geo.branches)
        np.testing.assert_array_equal(list(masks.values()), np.eye(4,5,dtype=bool))
        for branches in (dict(geo.branches, extra=geo.branches["feed0"]),
                         {k:v for k,v in geo.branches.items() if k != "exit1"}):
            with self.assertRaisesRegex(ValueError, "ambiguous_or_uncovered"):
                branch_masks(points,far,branches)
        points[0] += [.01,-.005,0]
        with self.assertRaisesRegex(ValueError,"uncovered"):
            branch_masks(points,far,geo.branches)

    def test_chamber_clearance_and_far_limits_precede_measurement(self):
        for change in (dict(length_mm=0), dict(radius_mm=12), dict(offset_mm=[1,1,1]),
                       dict(offset_mm=[0,0,0]), dict(kind="wall"), dict(radius_mm=True)):
            plan = manifest()
            plan["geometry"]["branches"]["feed0"].update(change)
            with self.assertRaises(ValueError):
                passage_for(plan)
        plan = manifest()
        plan["screen"]["far_radius_multiple"] = 2.5
        with self.assertRaisesRegex(ValueError,"intersects_chamber"):
            passage_for(plan)
        plan["local"][0]["radius_m"] = .018
        with self.assertRaisesRegex(ValueError,"interior_refinement"):
            passage_for(plan)

    def test_analytical_volume_shoulders_and_same_area_swaps(self):
        plan = manifest()
        geo = passage_for(plan)
        kinds = {"walls":"wall"}
        roles = {"walls":[]}
        def wall(surface, loops, area, center, normal=None):
            roles["walls"].append(dict(surface=surface, loops=loops, area_m2=area*math.pi*1.e-6,
                                       centroid_m=center, outward_normal=normal))
        wall("Cylinder",1,2640,[.01,.02,.02])
        for sign in (-1,1):
            wall("Plane",3,386,(sign+1)*np.array([.01,.02,.02]),sign*geo.axis)
        for key, branch in geo.branches.items():
            kinds[key] = branch.kind
            roles[key] = [dict(surface="Plane", planar=True, loops=1, area_m2=49*math.pi*1.e-6,
                               perimeter_m=.014*math.pi, centroid_m=branch.end, outward_normal=branch.normal)]
            wall("Cylinder",1,420,branch.end-.015*branch.normal)
        params = dict(kinds=kinds,recipe=dict(remaining_wall="walls"),
                      cad=dict(roles=roles,volume_m3=34920*math.pi*1.e-9))
        self.assertAlmostEqual(geo.verify(params), params["cad"]["volume_m3"])
        for change in (lambda r:r.update(feed0=r["feed1"],feed1=r["feed0"]),
                       lambda r:r["walls"][1].update(loops=2),lambda r:r["walls"].pop(),
                       lambda r:r["exit1"][0].update(perimeter_m=.05),
                       lambda r:r["exit0"][0].update(outward_normal=-geo.axis)):
            wrong = deepcopy(params)
            change(wrong["cad"]["roles"])
            with self.assertRaises(ValueError):
                geo.verify(wrong)
        params["cad"]["volume_m3"] *= .99
        with self.assertRaisesRegex(ValueError, "analytic_volume"):
            geo.verify(params)


class BranchComparison(unittest.TestCase):
    def test_empty_face_partition_allowed_but_empty_fluid_partition_fails(self):
        for kind in ("velocity-inlet","fluid"):
            zones = {"port":dict(kind=kind,count=10,partitions=[0,10])}
            expected = {"port":(kind,10)}
            if kind == "fluid":
                with self.assertRaisesRegex(ValueError,"inconsistent_native"):
                    _partition(zones,expected,2)
            else:
                _partition(zones,expected,2)

    def test_local_failure_not_hidden_by_far_field_aggregate(self):
        plan = manifest()
        keys = ["branch:"+k for k in plan["geometry"]["branches"]]
        regions = {k:dict(edge_median_m=.002, edges=120,centroids=105)
                   for k in ("ball","upstream","downstream","far",*keys)}
        regions["far"].update(edges=480,centroids=420)
        base = dict(regions=regions, boundary_sha256={"wall":"a"},prism_face_sha256={"tri":"b"},
                    exterior=dict(volume_m3=1.,port_areas={k:dict(area_m2=.1) for k in keys}))
        local = deepcopy(base)
        local["regions"]["ball"].update(edge_median_m=.001,centroids=200)
        result = _compare(base,local,plan["screen"])
        self.assertEqual(result["far_median_changes"][keys[1]],0)
        for change in (dict(edge_median_m=.0023),dict(edge_median_m=float("nan")),
                       dict(edges=119),dict(centroids=104),dict(edges=99),dict(centroids=99)):
            bad = deepcopy(local)
            bad["regions"][keys[1]].update(change)
            for k in ("edges","centroids"):
                if change.get(k) == 99:
                    bad["regions"]["far"][k] = sum(bad["regions"][branch][k] for branch in keys)
            with self.assertRaises(ValueError):
                _compare(base,bad,plan["screen"])
        del local["regions"][keys[-1]]
        with self.assertRaisesRegex(ValueError,"unmatched_regional"):
            _compare(base,local,plan["screen"])

    def test_multipage_figures_cover_long_names_exactly_once(self):
        rows = {"branch:long-name-"+str(n):{} for n in range(11)}
        data = dict(baseline=dict(regions=rows),refined=dict(regions=rows.copy()))
        panels = list(branch_panels(data))
        self.assertEqual([len(p) for p in panels],[3,4,4])
        self.assertEqual([k for p in panels for k in p],sorted(rows))
        self.assertEqual([v for p in panels for v in p.values()], ["P"+str(i+1) for i in range(11)])
        data["refined"]["regions"].popitem()
        with self.assertRaisesRegex(ValueError,"mismatched_plot"):
            list(branch_panels(data))
