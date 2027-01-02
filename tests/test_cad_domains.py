"""CAD intake requires explicit units, complete structures and independent draft files."""
from copy import deepcopy
from itertools import permutations, product
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from omp_fluent_mcp.cli_handlers import dispatch_extended_command
from omp_fluent_mcp.cli_parser import build_parser
from omp_platform.geometry import audit_iges_file
from omp_platform.geometry.features import _passage_faces, inspect_fluid, match_faces
from omp_platform.project import init_project
from omp_platform.store import sha256_file


def iges(*, scale="1.", unit="2,2HMM", prefix=",,"):
    product = "X"*63 + ",;2,2HMM"
    text = prefix + f"{len(product)}H{product},1HF,1HV,1HP,32,38,6,308,15,,{scale},{unit},1,0.1,;"
    records = {"S": [""], "G": [text[i:i+72] for i in range(0, len(text), 72)],
               "D": ["144", "144"], "P": ["144,0;"]}
    end = "".join(f"{letter}{len(rows):7d}" for letter, rows in records.items())
    records["T"] = [end]
    return "".join(f"{line:72s}{letter}{n:07d}\n" for letter, rows in records.items()
                   for n, line in enumerate(rows, 1))


class IgesIntake(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "sample.IGS"

    def audit(self, text):
        self.file.write_text(text, encoding="ascii")
        return audit_iges_file(self.file)

    def test_explicit_units_ignore_embedded_separators_across_records(self):
        for prefix in (",,", "1H,,1H;,"):
            for name, unit in (("2,2HMM", "mm"), ("6,1HM", "m"), ("10,2HCM", "cm"), ("1,2HIN", "in")):
                result = self.audit(iges(prefix=prefix, unit=name, scale="1.0D+0"))
                self.assertEqual(result["length_unit"], unit)
                self.assertEqual(result["verdict"], "EVIDENCE-COMPLETE")
                self.assertEqual(result["sha256"], sha256_file(self.file))

    def test_unsafe_units_sequences_and_truncation_stop_before_reader(self):
        for invalid in (iges(scale=".125"), iges(scale=""), iges(unit="3,2HMM"), iges(unit="6,2HMM"),
                        iges(unit="2,"), iges()[:-81], iges().replace("D0000002", "D0000001"),
                        iges().replace("P      1", "P      2"), iges().replace("G0000001", "G000001")):
            self.assertEqual(self.audit(invalid)["length_unit"], "unknown")
            with patch("omp_platform.geometry.features.subprocess.run") as reader:
                self.assertEqual(inspect_fluid(self.file, self.file, {})["status"], "blocked")
                reader.assert_not_called()


class DomainDraft(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(init_project(Path(tmp.name)/"projects", "test-domain")["project_dir"])
        self.work = self.project / "work/geometry"
        self.source = self.work / "original.stp"
        self.source.write_text("ISO-10303-21;\n#1=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));\n"
                               "#2=MANIFOLD_SOLID_BREP('solid',#3);\nEND-ISO-10303-21;\n", encoding="ascii")
        self.geometry = dict(valid=True, closed=True, solid_count=1, volume_m3=.001,
                             source=dict(valid=True, solids=1, shells=2,
                                         cavities=[dict(body=1, shell=2, volume_m3=.001)]),
                             faces=[dict(id="1:1", planar=True, area_m2=.01, outward_normal=[1.,0.,0.]),
                                    dict(id="1:2", planar=True, area_m2=.01, outward_normal=[-1.,0.,0.])])

    def read(self, geometry, *, draft=False, point=None):
        def worker(*args, env, **kwargs):
            self.assertEqual(env["OMP_CAD_DOMAIN"], "cavity")
            if point is not None:
                self.assertEqual(json.loads(env["OMP_CAVITY_POINT_M"]), list(point))
            if draft:
                path = Path(env["OMP_DRAFT_STEP"])
                self.assertEqual(path.parent.parent, self.work)
                path.write_bytes(self.source.read_bytes())
            output = "OMP_FEATURES=" + json.dumps(geometry)
            return SimpleNamespace(stdout=output.encode(), returncode=0)
        with patch("omp_platform.geometry.features.subprocess.run", side_effect=worker):
            return inspect_fluid(self.source, self.source, {"entry": {"area_m2": .01}}, cavity=True,
                                 draft_project=self.project if draft else None, cavity_point_m=point)

    def test_ambiguous_end_faces_do_not_bind_or_promote_draft(self):
        initial = sha256_file(self.source)
        report = self.read(self.geometry, draft=True)
        self.assertEqual(report["status"], "confirmation_required")
        self.assertEqual(report["bindings"], {})
        self.assertFalse(report["draft"]["promoted"])
        self.assertEqual(Path(report["draft"]["path"]).parent, self.work)
        self.assertEqual(sha256_file(self.source), initial)
        self.assertEqual(list((self.project / "inputs/geometry").iterdir()), [])
        with self.assertRaisesRegex(ValueError, "geometry_draft_exists"):
            self.read(self.geometry, draft=True)

    def test_cavity_needs_unique_host_and_verified_partition(self):
        for change in (dict(solid_count=2), dict(closed=False), dict(volume_m3=float("nan")),
                       dict(volume_m3=0.), dict(faces=[]), dict(source={}),
                       dict(source=dict(solids=2, cavities=[dict(volume_m3=.001)])),
                       dict(source=dict(solids=1, cavities=[dict(volume_m3=1.)]))):
            geometry = deepcopy(self.geometry)
            geometry.update(change)
            self.assertEqual(self.read(geometry, draft=True)["status"], "blocked")
            self.assertEqual(list(self.work.iterdir()), [self.source])

    def cavities(self):
        data = deepcopy(self.geometry)
        data["source"] = dict(
            valid=True, solids=2, shells=4, requested_point_m=[.1, 0., -.1],
            cavities=[dict(body=i, shell=2, volume_m3=.001, contains_point=i == 2)
                                           for i in (1, 2)],
            selection=dict(point_m=[.1, 0., -.1], body=2, shell=2, clearance_m=.01, tolerance_m=1e-10,
                           source_clearance_m=.01, source_tolerance_m=2e-10))
        return data

    def test_equal_size_cavities_use_explicit_si_point_and_do_not_collide(self):
        data = self.cavities()
        report = self.read(data, draft=True, point=(.1, 0, -.1))
        self.assertFalse(report["draft"]["promoted"])
        with self.assertRaisesRegex(ValueError, "geometry_draft_exists"):
            self.read(data, draft=True, point=(.1, -0., -.1))
        source = data["source"]
        source["requested_point_m"] = [.2, 0., -.1]
        source["selection"].update(body=1, point_m=source["requested_point_m"])
        for item in source["cavities"]:
            item["contains_point"] = item["body"] == 1
        other = self.read(data, draft=True, point=[.2, 0, -.1])
        self.assertNotEqual(report["draft"]["path"], other["draft"]["path"])
        self.assertFalse(list((self.project / "inputs/geometry").iterdir()))

    def test_cavity_selection_rejects_invalid_coordinates_before_native_read(self):
        with patch("omp_platform.geometry.features.subprocess.run") as worker:
            for point in ([], [0, 0], [0, 0, 0, 0], [False, 1, 1], "123", [0, "0", 0],
                          [float("nan"), 0, 0], [float("inf"), 0, 0], [1e308, 1, 2]):
                with self.assertRaisesRegex(ValueError, "invalid_cavity_point"):
                    inspect_fluid(self.source, self.source, {}, cavity=True, cavity_point_m=point)
            for option in ([], ["--through-passage"]):
                args = build_parser().parse_args(["geometry-features", str(self.source), *option,
                                                  "--cavity-point-m", "0", "-1", "1"])
                results = []
                self.assertEqual(dispatch_extended_command(args, results.append), 2)
                self.assertEqual(results[0]["reason"], "cavity_point_requires_sealed_cavity")
            worker.assert_not_called()

    def test_missing_ambiguous_or_mismatched_selection_cannot_publish_a_draft(self):
        point = [.1, 0, -.1]
        for part, delta in [
            ("source", dict(selection=None)), ("source", dict(shells=3)), ("source", dict(valid=False)),
            ("source", dict(cavities=[None, None])), ("selection", dict(point_m=[100, 0, -100])),
            ("selection", dict(point_m=[.1, False, -.1])), ("selection", dict(body=1)),
            ("selection", dict(shell=1)), ("selection", dict(clearance_m=1e-10)),
            ("selection", dict(clearance_m=float("nan"))), ("selection", dict(tolerance_m=0)),
            (0, dict(shell=3)), ("source", dict(requested_point_m=[.1, 0., 1.])),
            ("selection", dict(source_tolerance_m=.01)), ("selection", dict(source_clearance_m=None)),
            (0, dict(contains_point=True)), (1, dict(contains_point=False)), (0, dict(body=2)),
            (1, dict(contains_point=1)), (1, dict(volume_m3=.002)), (0, dict(volume_m3=False)),
        ]:
            data = self.cavities()
            src = data["source"]
            target = src if part == "source" else src[part] if isinstance(part, str) else src["cavities"][part]
            target.update(delta)
            with self.subTest(part=part, delta=delta):
                self.assertEqual(self.read(data, draft=True, point=point)["reason"], "inconsistent_cavity_readback")
        self.assertEqual(self.read(self.cavities(), draft=True)["status"], "blocked")
        self.assertEqual(self.read(self.geometry, draft=True, point=point)["status"], "blocked")
        self.assertEqual(list(self.work.iterdir()), [self.source])

    def test_native_rejection_is_bound_to_the_requested_point(self):
        point = [1, 2, 3]
        result = dict(blocked="expected_one_cavity_at_point", source=dict(requested_point_m=point))
        self.assertEqual(self.read(result, point=point)["reason"], result["blocked"])
        for request in ([1, 3, 2], None, [True, 2, 3]):
            result["source"]["requested_point_m"] = request
            self.assertEqual(self.read(result, point=point)["reason"], "inconsistent_cavity_readback")

    def test_native_point_requires_positive_finite_clearance_beyond_each_shapes_tolerance(self):
        from omp_platform.geometry.freecad_worker import _confirm_point
        selection = dict(point_m=[.001, .002, .003])
        standins = dict(FreeCAD=SimpleNamespace(Vector=lambda *args: args), Part=SimpleNamespace(Vertex=tuple))
        solid = SimpleNamespace(OuterShell=SimpleNamespace(distToShape=lambda point: (1e-5,)),
                                isInside=lambda point, tol, boundary: point == (1., 2., 3.) and not boundary)

        def reject(reason):
            raise ValueError(reason)

        with patch.dict("sys.modules", standins):
            for tol in (float("nan"), float("inf"), -1., 0., 1e-5, 1e-4):
                solid.getTolerance = lambda mode: tol
                with self.assertRaisesRegex(ValueError, "unverified_cavity"):
                    _confirm_point(solid, selection, reject)
            solid.getTolerance = lambda mode: 1e-6
            _confirm_point(solid, selection, reject)
            self.assertAlmostEqual(selection["clearance_m"], 1e-8, places=14)
            self.assertAlmostEqual(selection["tolerance_m"], 1e-9, places=14)

    def test_default_cavity_requires_a_valid_single_host_and_one_inner_shell(self):
        for change in (dict(valid=False), dict(shells=3), dict(requested_point_m=[1, 2, 3]),
                       dict(cavities=[dict(volume_m3=.001, body=2, shell=2)])):
            data = deepcopy(self.geometry)
            data["source"].update(change)
            self.assertEqual(self.read(data, draft=True)["status"], "blocked")
        self.assertEqual(list(self.work.iterdir()), [self.source])

    def test_reject_cross_project_and_disallow_read_failure(self):
        other = init_project(self.project.parent, "separate")["project_dir"]
        with self.assertRaisesRegex(ValueError, "same_project_geometry"):
            inspect_fluid(self.source, self.source, {}, draft_project=other)
        blocked = self.read(dict(blocked="iges_requires_closed_surface_set"))
        self.assertEqual(blocked["reason"], "iges_requires_closed_surface_set")

    def passage(self):
        result = deepcopy(self.geometry)
        result["source"] = dict(bounded_regions=1, rim_count=2, passage_volume_m3=.001)
        result["openings"] = dict(face_ids=["1:1", "1:2"], wall_area_m2=.01)
        result["faces"].append(dict(result["faces"][0], id="1:3"))
        for face in result["faces"]:
            face["loops"] = 1
        return result

    def through(self, data, roles, *, draft=True):
        def worker(*args, env, **kwargs):
            self.assertEqual(env["OMP_CAD_DOMAIN"], "passage")
            self.assertEqual(Path(env["OMP_CAD_READER"]).name, "freecad_worker.py")
            if draft:
                Path(env["OMP_DRAFT_STEP"]).write_bytes(self.source.read_bytes())
            return SimpleNamespace(stdout=("OMP_FEATURES=" + json.dumps(data)).encode(), returncode=0)
        with patch("omp_platform.geometry.features.subprocess.run", side_effect=worker):
            return inspect_fluid(self.source, self.source, roles, passage=True, draft_project=self.project if draft else None)

    def junction(self, *, rotated=False):
        data = self.passage()
        data["source"]["rim_count"] = 3
        data["openings"]["face_ids"].append("1:4")
        data["faces"].append(dict(data["faces"][0], id="1:4", outward_normal=[0., 1., 0.]))
        for face in data["faces"]:
            x, y, z = face["outward_normal"]
            if rotated:
                x, y = .6*x-.8*y, .8*x+.6*y
            face.update(area_m2=.0001, surface="Plane", outward_normal=[x, y, z],
                        centroid_m=[.05*x+(.2 if rotated else 0), .05*y, z])
        data["openings"]["wall_area_m2"] = .0001
        return data

    def test_joint_selection_only_for_verified_complete_passage(self):
        data = self.passage()
        for face in data["faces"][:2]:
            face["area_m2"] = .0001
        roles = dict(feed=dict(normal=[-1., 0., 0.]), discharge=dict(area_m2=.0001))
        independent = match_faces(data["faces"][:2], roles)
        self.assertEqual(independent["status"], "confirmation_required")
        self.assertEqual(independent["bindings"], {})
        report = self.through(data, roles)
        self.assertEqual(report["status"], "matched")
        self.assertEqual(report["candidates"], independent["candidates"])
        self.assertEqual(report["bindings"], {"feed": "1:2", "discharge": "1:1"})
        self.assertEqual(report["alternatives"], [])
        self.assertTrue(report["draft"]["requires_geometry_signoff"])
        self.assertFalse(report["draft"]["promoted"])

    def test_three_way_assignment_is_geometric_and_order_independent(self):
        for rotated in (False, True):
            for reverse in (False, True):
                with self.subTest(rotated=rotated, reverse=reverse):
                    data = self.junction(rotated=rotated)
                    roles = dict(a=dict(normal=data["faces"][1]["outward_normal"]),
                                 b=dict(normal=data["faces"][0]["outward_normal"]), c=dict(area_m2=.0001))
                    if reverse:
                        roles = dict(reversed(roles.items()))
                        data["faces"].reverse()
                        data["openings"]["face_ids"].reverse()
                    report = self.through(data, roles, draft=False)
                    self.assertEqual(report["bindings"], {"a": "1:2", "b": "1:1", "c": "1:4"})
                    self.assertEqual(report["connected_ports"], ["a", "b", "c"])
                    self.assertCountEqual(report["candidates"]["c"], ["1:1", "1:2", "1:4"])

    def test_ambiguous_or_impossible_passage_never_publishes_partial_roles(self):
        area = dict(area_m2=.0001)
        fixed = dict(normal=[-1., 0., 0.])
        for roles in (dict(a=fixed, b=area, c=area), dict(a=fixed, b=fixed, c=area),
                      dict(a=fixed, b=area), dict(a=fixed, b=dict(area, id="1:1"), c=area)):
            with self.subTest(roles=roles):
                result = self.through(self.junction(), roles)
                self.assertEqual(result["status"], "confirmation_required")
                self.assertEqual(result["bindings"], {})
                self.assertEqual(result["connected_ports"], [])
                self.assertNotIn("draft", result)
        result = self.through(self.junction(), dict(a=fixed, b=area, c=area))
        self.assertCountEqual([f["id"] for f in result["alternatives"]], ["1:1", "1:4"])
        self.assertEqual(list(self.work.iterdir()), [self.source])

    def test_joint_geometry_rechecked_without_ids_for_export(self):
        roles = dict(a=dict(id="1:2", normal=[-1., 0., 0.]), b=dict(normal=[1., 0., 0.]), c=dict(area_m2=.0001))
        report = self.through(self.junction(), roles)
        self.assertEqual(report["bindings"], {"a": "1:2", "b": "1:1", "c": "1:4"})
        self.assertTrue(report["draft"]["requires_geometry_signoff"])
        self.assertFalse(report["draft"]["promoted"])

    def test_degenerate_cap_cannot_be_inferred_by_elimination(self):
        for invalid in (dict(outward_normal=None), dict(outward_normal=[0., 0., 0.]),
                        dict(outward_normal=[float("nan"), 1., 0.]),
                        dict(centroid_m=[0., 0., float("inf")])):
            data = self.passage()
            data["faces"][0].update(invalid)
            result = self.through(data, dict(a=dict(normal=[-1., 0., 0.]), b=dict(area_m2=.01)))
            self.assertEqual(result["bindings"], {})
            self.assertNotIn("draft", result)
        duplicate = self.junction()
        duplicate["faces"][-1] = dict(duplicate["faces"][0], id="1:4")
        report = self.through(duplicate, dict(a=dict(normal=[-1., 0., 0.]), b=dict(normal=[1., 0., 0.]),
                                              c=dict(area_m2=.0001)))
        self.assertEqual(report["bindings"], {})
        self.assertNotIn("draft", report)

    def test_complete_passage_against_small_enumeration(self):
        data = self.junction()
        first, second, _, third = data["faces"]
        third.update(area_m2=.0002, outward_normal=second["outward_normal"])
        ids = (first["id"], second["id"], third["id"])
        # Expected edges come from construction, independently of the candidate table.
        constraints = [
            (dict(centroid_m=face["centroid_m"]), {face["id"]}) for face in (first, second, third)
        ] + [(dict(area_m2=.0001), set(ids[:2])), (dict(normal=[-1., 0., 0.]), set(ids[1:])),
             (dict(surface="Plane"), set(ids)), (dict(area_m2=.0003), set())]
        for choices in product(constraints, repeat=3):
            roles = dict(zip("abc", (rule for rule, _ in choices)))
            solutions = [dict(zip("abc", p)) for p in permutations(ids)
                         if all(face in allowed for face, (_, allowed) in zip(p, choices))]
            with self.subTest(roles=roles):
                result = self.through(data, roles, draft=False)
                self.assertEqual(result["bindings"], solutions[0] if len(solutions) == 1 else {})
                self.assertEqual(result["status"], "matched" if len(solutions) == 1 else "confirmation_required")
                if len(solutions) > 1:
                    ambiguous = [set(s[k] for s in solutions) for k in roles]
                    self.assertEqual({f["id"] for f in result["alternatives"]},
                                     set().union(*(s for s in ambiguous if len(s) > 1)))

    def test_all_caps_accounted_for_and_identical_wall_excluded(self):
        data = self.passage()
        roles = dict(feed=dict(normal=[-1., 0., 0.]), discharge=dict(normal=[1., 0., 0.]))
        for incomplete in ({}, {"feed": roles["feed"]}, dict(roles, discharge=dict(id="1:3")),
                           dict(roles, discharge=roles["feed"])):
            result = self.through(data, incomplete)
            self.assertEqual(result["status"], "confirmation_required")
            self.assertFalse(result["bindings"])
            self.assertNotIn("draft", result)
            self.assertEqual({f["id"] for f in result["alternatives"]}, {"1:1", "1:2"})
            self.assertEqual(list(self.work.iterdir()), [self.source])
        report = self.through(data, roles)
        self.assertEqual(report["bindings"], {"feed": "1:2", "discharge": "1:1"})
        self.assertEqual(report["domain"], "passage")
        self.assertFalse(report["draft"]["promoted"])

    def test_unplanned_third_opening_prevents_two_port_draft(self):
        data = self.passage()
        data["source"]["rim_count"] = 3
        data["openings"]["face_ids"].append("1:4")
        data["faces"].append(dict(data["faces"][0], id="1:4", area_m2=1e-7))
        result = self.through(data, dict(feed=dict(id="1:1"), outlet=dict(id="1:2")))
        self.assertEqual(result["reason"], "all_openings_require_unique_roles")
        self.assertFalse(result["bindings"])
        self.assertEqual(list(self.work.iterdir()), [self.source])

    def test_draft_rejects_roles_that_depend_on_step_face_numbering(self):
        for rule in ({}, {"area_m2": .01}):
            result = self.through(self.passage(), dict(feed=dict(rule, id="1:1"), outlet=dict(rule, id="1:2")))
            self.assertEqual(result["reason"], "physical_opening_anchors_required")
            self.assertEqual(result["bindings"], {})
            self.assertEqual(list(self.work.iterdir()), [self.source])

    def test_duplicate_selector_is_rejected_before_reading_cad(self):
        request = self.work / "selectors.json"
        request.write_text('{"feed":{"id":"1:1"},"feed":{"id":"1:2"}}')
        args = build_parser().parse_args(["geometry-features", str(self.source), "--through-passage",
                                          "--selectors", str(request)])
        results = []
        with patch("omp_platform.geometry.features.subprocess.run") as launch:
            self.assertEqual(dispatch_extended_command(args, results.append), 2)
            launch.assert_not_called()
        self.assertIn("duplicate", results[0]["reason"])

    def test_inconsistent_native_topology_and_areas_fail_closed(self):
        for section, changes in (("source", dict(bounded_regions=2)), ("source", dict(rim_count=3)),
                                 ("source", dict(passage_volume_m3=1.)),
                                 ("openings", dict(face_ids=["1:1", "1:1"])),
                                 ("openings", dict(face_ids=["1:2", "missing"])),
                                 ("openings", dict(wall_area_m2=1.))):
            data = self.passage()
            data[section].update(changes)
            with self.assertRaisesRegex(ValueError, "inconsistent_passage"):
                _passage_faces(data)
        for change in (dict(loops=2), dict(area_m2=float("inf")), dict(planar=False), dict(id="1:2")):
            data = self.passage()
            data["faces"][0].update(change)
            with self.assertRaisesRegex(ValueError, "inconsistent_passage"):
                _passage_faces(data)
        with self.assertRaisesRegex(ValueError, "conflicting_cad_domains"):
            inspect_fluid(self.source, self.source, {}, cavity=True, passage=True)
