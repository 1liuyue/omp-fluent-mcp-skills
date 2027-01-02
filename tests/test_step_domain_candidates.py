"""Offline decisions and protocol failures, including machines without OCCT."""
import json
from copy import deepcopy
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from omp_fluent_mcp.cli_handlers import dispatch_extended_command
from omp_fluent_mcp.cli_parser import build_parser
from omp_platform.geometry import audit_step_file
from omp_platform.geometry._candidate_units import resolve_units
from omp_platform.geometry._domain_candidates import decide, validate_rules
from omp_platform.geometry.features import inspect_candidates
from omp_platform.security import build_minimal_env
from omp_platform.store import sha256_file


INCH = """ISO-10303-21;
HEADER;ENDSEC;DATA;
#20=ADVANCED_BREP_SHAPE_REPRESENTATION('literal '' #40; #77',(#7),#10);
#7=AXIS2_PLACEMENT_3D('', $,$,$);
#10=(GEOMETRIC_REPRESENTATION_CONTEXT(3)
GLOBAL_UNIT_ASSIGNED_CONTEXT((#30)) REPRESENTATION_CONTEXT('',''));
#40=(LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.));
#30=(CONVERSION_BASED_UNIT('INCH',#9) LENGTH_UNIT() NAMED_UNIT(#17));
#17=DIMENSIONAL_EXPONENTS(1.,0.,0.,0.,0.,0.,0.);
#9=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(/* #40 */25.4),#40);
ENDSEC;END-ISO-10303-21;"""


class CandidateRead(TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "source.stp"
        self.path.write_text(INCH)
        self.config = self.path.with_suffix(".toml")
        self.config.write_text('freecad_exe = "missing-command"')

    def test_conversion_context_does_not_change_old_verdict(self):
        for literal in ("25.4", "2.54E+1", "25400.E-3"):
            self.path.write_text(INCH.replace("25.4", literal))
            audit = audit_step_file(self.path)
            self.assertEqual(audit["reason"], "mixed_length_units_detected")
            proof = resolve_units(self.path, audit)
            self.assertEqual((proof["scale_to_m_numerator"], proof["scale_to_m_denominator"]), (127, 5000))
            self.assertEqual(proof["sha256"], audit["sha256"])
            self.assertEqual(inspect_candidates(self.path, None, {})["status"], "unavailable")

    def test_each_si_shape_representation_uses_a_3d_length_context(self):
        context = ("(GEOMETRIC_REPRESENTATION_CONTEXT(3) GLOBAL_UNIT_ASSIGNED_CONTEXT((#7)) "
                   "REPRESENTATION_CONTEXT('',''))")
        first = "#1=ADVANCED_BREP_SHAPE_REPRESENTATION('a''b',(#5),#8);"
        second = "#2=SHAPE_REPRESENTATION('',(#5),#9);"
        for prefix, unit in (("$", "m"), (".MILLI.", "mm"), (".CENTI.", "cm")):
            header = ("ISO-10303-21;HEADER;ENDSEC;DATA;#5=AXIS2_PLACEMENT_3D('',$,$,$);"
                      f"#7=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT({prefix},.METRE.));#8={context};")

            def proof(body):
                self.path.write_text(header + body + "ENDSEC;END-ISO-10303-21;")
                audit = audit_step_file(self.path)
                self.assertEqual(audit["length_unit"], unit)
                self.assertEqual(audit["reason"], "ok")
                return resolve_units(self.path, audit)

            self.assertEqual(proof(first + second + f"#9={context};")["model_unit"], unit)
            for invalid in ("REPRESENTATION_CONTEXT('','')", "GLOBAL_UNIT_ASSIGNED_CONTEXT((#7))",
                            context.replace("(3)", "(2)"), context.replace("GEOMETRIC_", "FAKE_"),
                            context.replace("GLOBAL_UNIT_ASSIGNED_CONTEXT((#7))", "")):
                for representations in (second, first + second):
                    with self.subTest(unit=unit, invalid=invalid, shapes=representations):
                        with self.assertRaises(ValueError):
                            proof(representations + f"#9={invalid};")
            for malformed in ("", first.replace(",#8);", ",$);"), first.replace("(#5)", "()")):
                with self.assertRaises(ValueError):
                    proof(malformed)

    def test_extra_unit_references_and_invalid_conversions(self):
        for before, after in [
            ("25.4", "25.399999999999999"), ("25.4", "25.400000000000001"),
            ("25.4", "254E-99999"), ("25.4", "0" * 80 + "25.4"),
            ("'INCH'", "'OTHER'"), (".MILLI.", "$"), ("#30))", "#30,#40))"),
            ("1.,0.,", "0.,1.,"), ("#17)", "#18)"), ("#9)", "#30)"),
            ("#9)", "#77)"), ("#9=", "#7="), ("#9=", "/* #9="),
            ("#9=", "#90=OTHER(#40);#9="), ("#9=", "#90=OTHER(#9);#9="),
            ("#9=", "#90=OTHER(#30);#9="), ("#9=", "#90=OTHER(#90);#9="),
            ("#9=", "#90=(LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT($,.METRE.));#9="),
            ("#9=", "#90=(LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.));#9="),
            ("#9=", "#90=GLOBAL_UNIT_ASSIGNED_CONTEXT((#40));#9="),
            ("#9=", "#90=PRODUCT('#9=LENGTH_MEASURE_WITH_UNIT(25.4,#40);');#99="),
            ("END-ISO-10303-21;", ""), ("#40);", "#40)"), ("#10);", "#7);"),
        ]:
            with self.subTest(change=after):
                self.path.write_text(INCH.replace(before, after))
                self.assertEqual(inspect_candidates(self.path, None, {})["status"], "blocked")

    def test_readback_is_bound_to_source_and_single_success(self):
        audit = audit_step_file(self.path)
        self.path.write_text(INCH + "\n")
        with self.assertRaises(ValueError):
            resolve_units(self.path, audit)
        marker = b'OMP_FEATURES={"blocked":"native_rejection"}'
        for status, payload in [(1, marker), (0, marker + marker), (0, b"OMP_FEATURES={}"),
                                (0, b'OMP_FEATURES={"volume_m3":NaN}'), (0, b"")]:
            with patch("subprocess.run", return_value=subprocess.CompletedProcess([], status, payload, b"")):
                report = inspect_candidates(self.path, self.path, {})
                self.assertEqual(report["status"], "blocked")
                self.assertNotEqual(report["reason"], "native_rejection")

        def changed(*args, **kwargs):
            self.path.write_text(INCH)
            return subprocess.CompletedProcess([], 0, marker, b"")

        with patch("subprocess.run", side_effect=changed):
            self.assertEqual(inspect_candidates(self.path, self.path, {})["reason"], "unverified_geometry_read")
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("cad", 90)):
            self.assertEqual(inspect_candidates(self.path, self.path, {})["reason"], "cad_timeout")

    def test_cli_errors_do_not_create_drafts(self):
        rules = self.path.with_suffix(".json")
        rules.write_text('{"feed":{"surface":"Plane"},"feed":{"surface":"Plane"}}')
        for args in (["--draft-project", str(self.path.parent)], ["--through-passage"],
                     ["--sealed-cavity"], ["--cavity-point-m", "0", "0", "0"],
                     ["--candidate-point-m", "inf", "0", "0"], ["--selectors", str(rules)], None):
            options = ["--domain-candidates", *args] if args else ["--candidate-point-m","0","0","0"]
            parsed = build_parser().parse_args(["geometry-features", str(self.path), *options,
                                                "--config-path", str(self.config)])
            events = []
            self.assertEqual(dispatch_extended_command(parsed, events.append), 2)
            self.assertEqual(events[0]["status"], "blocked")
            self.assertTrue(events[0]["read_only"] and events[0]["requires_geometry_signoff"])
            self.assertFalse(events[0]["promoted"] or events[0]["mesh_qualified"])
            self.assertEqual(events[0]["physical_verdict"], "UNKNOWN")
        self.assertFalse((self.path.parent / "work").exists())
        iges = self.path.with_suffix(".igs")
        iges.write_text(INCH)
        self.assertEqual(inspect_candidates(iges, None, {})["status"], "blocked")


def region(key, y, hit=False):
    ports = [dict(id=f"1:{i}", planar=True, surface="Plane", area_m2=1.,
                  centroid_m=[x, y+dy, 0], outward_normal=[x,0,0])
             for i, (x, dy) in enumerate([(-1,0), (1,1), (1,-1)], 1)]
    return dict(candidate_id=key, kind="through_passage", openings=ports, opening_count=3, volume_m3=1,
                selection=dict(inside=hit), witness=dict(point_m=[0,y,0]), exclusions=[], missing_evidence=[])


class CandidateDecisions(TestCase):
    def test_point_then_joint_port_decision(self):
        point = [0,5,0]
        for p, rules, status in [(None, {}, "multiple_domains"), (point, {}, "unbound_openings"),
                                  (point, {"in": dict(normal=[-1,0,0]), "out": dict(normal=[1,0,0]),
                                           "upper": dict(centroid_m=[1,6,0])}, None)]:
            answer = decide([], [region("A", 0), region("B", 5, True)], p, rules)
            if status:
                self.assertEqual(answer["clarifications"][0]["reason"], status)
                self.assertFalse(answer["bindings"])
            else:
                self.assertEqual(answer["status"], "advisory")
                self.assertEqual(answer["bindings"], {"in":"1:1", "out":"1:3", "upper":"1:2"})
            self.assertEqual(answer["selected_candidate"], "B" if p else None)

    def test_ambiguous_or_impossible_roles_never_bind(self):
        left, right = dict(normal=[-1,0,0]), dict(normal=[1,0,0])
        for rules, why in [
            ([left,right], "role_count_mismatch"),
            ([left,left,right], "no_complete_assignment"),
            ([right,right,right], "no_complete_assignment"),
            ([left,right,right], "interchangeable_openings"),
            ([left,dict(right,id="1:2"),right], "interchangeable_openings"),
            ([left,dict(id="1:2"),dict(centroid_m=[1,-1,0])], "physical_opening_anchors_required"),
        ]:
            result = decide([], [region("X", 0)], None, {str(i): v for i,v in enumerate(rules)})
            self.assertFalse(result["bindings"])
            self.assertEqual(result["reason"], why)
            if why == "interchangeable_openings":
                self.assertEqual(result["clarifications"][0]["requested_evidence"], "centroid_m")
                self.assertEqual(len(result["clarifications"][0]["alternatives"]), 2)

    def test_index_cannot_choose_between_domains(self):
        rules = dict(feed=dict(normal=[-1,0,0],id="1:1"), a=dict(normal=[1,0,0]), b=dict(normal=[1,0,0]))
        self.assertIsNone(decide([], [region("A",0), region("B",10)], None, rules)["selected_candidate"])
        collision = decide([], [region("A",0,True), region("A",10)], [0,0,0], {})
        self.assertEqual(collision["reason"], "geometry_signature_collision")

    def test_bad_rules(self):
        for value in [dict(area_m2=True), dict(normal=[0,0,0]), dict(surface=[]), dict(id=False),
                      dict(centroid_m=[0,float("nan"),0]), dict(unknown=True), {}]:
            with self.assertRaises(ValueError):
                validate_rules({"feed": value})


def perturbations(name, raw):
    def cases():
        yield 'nonfinite', lambda x: x['regions'][0].update(volume_m3=float('nan'))
        yield 'bool', lambda x: x['regions'][0]['faces'][0].update(area_m2=True)
        yield 'missing', lambda x: x.pop('exterior_volume_m3')
        yield 'index', lambda x: x['regions'][0]['faces'][0].update(material=0)
        yield 'mother', lambda x: x['conservation'].update(before_m3=1., after_m3=1., relative_error=0.)
        yield 'exterior', lambda x: x.update(exterior_volume_m3=x['exterior_volume_m3']*1.01)
        yield 'unsealed', lambda x: x['unsealed_volumes_m3'].__setitem__(0,x['unsealed_volumes_m3'][0]*.99)
        yield 'scale', lambda x: x['conservation'].update(scale_m3=1.)
        yield 'error', lambda x: x['conservation'].update(relative_error=1e-9)
        yield 'source-face', lambda x: x['sources'][0]['faces'][0].update(centroid_m=[7.,8.,9.])
        yield 'region-face', lambda x: x['regions'][0]['faces'][0].update(centroid_m=[7.,8.,9.])
        yield 'material', lambda x: x['materials'][0]['centroid_m'].__setitem__(1,.021)
        if raw['partitions']:
            yield 'partition', lambda x: x['partitions'][0].update(before_m3=1., after_m3=1., relative_error=0.)
            yield 'opening', lambda x: next(f for r in x['regions'] for f in r['faces']
                                           if f['kind']=='opening')['centroid_m'].__setitem__(2,.02003)
        if 'first_partition' in raw:
            yield 'first', lambda x: x['first_partition']['regions_m3'].__setitem__(0,.002)
        if name == 'S7':
            def swap_cavities(x):
                x['unsealed_owners'] = [3-n if n else n for n in x['unsealed_owners']]

            def swap_inserts(x):
                for r in x['regions']:
                    for f in r['faces']:
                        if f['kind']=='obstacle_wall':
                            f['material'] = 5 - f['material']

            def move_insert(x):
                source = next(r for r in x['regions'] if r['shells'] > 1)
                target = next(r for r in x['regions'] if r['shells'] == 1)
                faces = [f for f in source['faces'] if f['kind']=='obstacle_wall' and f['material']==2]
                assert faces
                for f in faces:
                    source['faces'].remove(f)
                    target['faces'].append(f)
                for r, delta in ((source,-1),(target,1)):
                    r['shells'] += delta
                    r['face_count'] = len(r['faces'])
                    r['area_m2'] = sum(f['area_m2'] for f in r['faces'])
                    for i, f in enumerate(r['faces'], 1):
                        f['id'] = f"{r['region']}:{i}"
            yield 'cavities', swap_cavities
            yield 'exchange', swap_inserts
            yield 'move', move_insert
    for label, change in cases():
        x = deepcopy(raw)
        change(x)
        assert x != raw
        yield label, x


def compensated_volumes(raw):
    # Keep the shared integrals, aggregate balances and error fields unchanged.
    n = len(raw["unsealed_volumes_m3"])
    for factor in (2, .5):
        data = deepcopy(raw)
        final = data["partitions"][0]
        v = final["shared_components_m3"][n]
        data["exterior_volume_m3"] = factor * v
        final["reference_shifts_m3"][n] = (1-factor) * v
        yield f"exterior-{factor}", data

    data = deepcopy(raw)
    data["unsealed_volumes_m3"][0] *= 2
    for entry, j in [(data["conservation"], 1 + len(data["materials"])),
                     *((p, 0) for p in data["partitions"])]:
        entry["reference_shifts_m3"][j] = entry["shared_components_m3"][j] - data["unsealed_volumes_m3"][0]
    yield "unsealed", data

    if "first_partition" in raw:
        for field, j in (("exterior_m3", n), ("regions_m3", n+1)):
            data = deepcopy(raw)
            first = data["partitions"][1]
            half = first["shared_components_m3"][j] / 2
            if j == n:
                data["first_partition"][field] = half
            else:
                data["first_partition"][field][0] = half
            first["reference_shifts_m3"][j] = half
            yield "first-" + field, data


@skipUnless(os.environ.get("OMP_TEST_FREECADCMD"), "Set OMP_TEST_FREECADCMD to exercise STEP booleans")
class NativeMatrix(TestCase):
    def reject_disturbances(self, path, exe, changes, point=None):
        for label, data in changes:
            with self.subTest(case=path.name, disturbance=label):
                payload = b"OMP_FEATURES=" + json.dumps(data).encode()
                response = subprocess.CompletedProcess([], 0, payload, b"")
                with patch("subprocess.run", return_value=response):
                    answer = inspect_candidates(path, exe, {}, point)
                self.assertEqual(answer["status"], "blocked")
                self.assertFalse(answer.get("candidates") or answer.get("source_bodies") or answer.get("selected_candidate")
                                 or answer.get("bindings") or answer["mesh_qualified"])
                self.assertEqual(answer["physical_verdict"], "UNKNOWN")

    def check_points(self, path, exe):
        for point, expected in (([1., 1., 1.], "blocked"), ([.03, .03, .02], "advisory")):
            result, raw = self.capture(path, exe, point)
            self.assertEqual(result["status"], expected)
            for key in ("sources", "regions"):
                data = deepcopy(raw)
                if expected == "blocked":
                    data[key][0]["selection"]["inside"] = True
                else:
                    data[key][0]["witness"]["clearance_m"] = .1
                self.reject_disturbances(path, exe, [(key, data)], point)
            if expected == "advisory":
                raw["regions"][0]["selection"]["clearance_m"] = .007
                self.reject_disturbances(path, exe, [("false-clearance", raw)], point)

    @staticmethod
    def capture(path, exe, point=None):
        captured = []
        run = subprocess.run

        def capture(*args, **kwargs):
            proc = run(*args, **kwargs)
            captured.append(proc)
            return proc

        with patch("subprocess.run", side_effect=capture):
            result = inspect_candidates(path, exe, {}, point)
        raw = json.loads(captured[0].stdout.split(b"OMP_FEATURES=")[1].splitlines()[0]) if captured else None
        return result, raw

    def test_compared_with_constructive_solids(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = os.environ["OMP_TEST_FREECADCMD"]
            driver = Path(__file__).resolve().with_name("test_step_domain_candidates_native.py")

            def native(**options):
                home = dict.fromkeys(("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                                      "FREECAD_USER_HOME", "TEMP", "TMP"), tmp)
                env = build_minimal_env(extra=dict(home, **options))
                code = f"import runpy; runpy.run_path({str(driver)!r}, run_name='__main__')"
                proc = subprocess.run([exe, "-c", code], env=env, cwd=root, timeout=90,
                                      capture_output=True, stdin=subprocess.DEVNULL)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                return proc.stdout

            native(OMP_GENERATE_FIXTURES="1")
            self.assertTrue((root/"generated").exists())
            before = {p: sha256_file(p) for p in root.glob("*.step")}
            for path in before:
                result, raw = self.capture(path, exe)
                with self.subTest(case=path.name):
                    if path.stem in {"edge","overlap","partial","compound","unknown","open",
                                     "partial_plug","full_plug","coplanar","tangent","joined_plug"}:
                        self.assertEqual(result["status"], "blocked")
                    else:
                        self.assertEqual(result["status"], "confirmation_required", result.get("reason"))
                        self.assertFalse(result["bindings"])
                        self.assertEqual(bool(result["candidates"]), path.stem != "solid")
                        (root/("new"+path.stem+".out")).write_text(json.dumps(result))
                        if path.stem.startswith("S") and path.stem != "S7":
                            evidence = result["partition"]
                            self.assertEqual(evidence["material_section_count"], 2)
                            self.assertEqual(evidence["internal_sections"], int(path.stem.startswith("S6")))
                            self.assertEqual(evidence["planar_rims"], evidence["rim_count"] + 2)
                        if path.stem in {"G06", "G11", "S7", "contact"}:
                            self.reject_disturbances(path, exe, perturbations(path.stem, raw))
                        if path.stem in {"G01", "G06"}:
                            self.reject_disturbances(path, exe, compensated_volumes(raw))
                        if path.stem == "G07":
                            self.check_points(path, exe)
                        if path.stem == "G10":
                            valid, _ = self.capture(path, exe, [.01,.03,.02])
                            obstacle, _ = self.capture(path, exe, [.027,.03,.02])
                            self.assertTrue(valid["selected_candidate"])
                            self.assertEqual(obstacle["reason"], "point_in_material")
                            self.assertIsNone(obstacle["selected_candidate"])
            self.assertEqual(before, {p: sha256_file(p) for p in root.glob("*.step")})
            self.assertIn(b"NATIVE_CHECKS_PASSED", native(SRC=str(driver.parents[1]/"src")))
            self.assertEqual(len(json.loads((root/"truth.json").read_text())), 31)
