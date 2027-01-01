"""Offline decisions and protocol failures, including machines without OCCT."""
import json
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


@skipUnless(os.environ.get("OMP_TEST_FREECADCMD"), "Set OMP_TEST_FREECADCMD to exercise STEP booleans")
class NativeMatrix(TestCase):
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
                result = inspect_candidates(path, exe, {})
                with self.subTest(case=path.name):
                    if path.stem in {"edge","overlap","partial","compound","unknown","open"}:
                        self.assertEqual(result["status"], "blocked")
                    else:
                        self.assertEqual(result["status"], "confirmation_required", result.get("reason"))
                        self.assertFalse(result["bindings"])
                        self.assertEqual(bool(result["candidates"]), path.stem != "solid")
                        (root/("new"+path.stem+".out")).write_text(json.dumps(result))
            self.assertEqual(before, {p: sha256_file(p) for p in root.glob("*.step")})
            self.assertIn(b"NATIVE_CHECKS_PASSED", native(SRC=str(driver.parents[1]/"src")))
            self.assertEqual(len(json.loads((root/"truth.json").read_text())), 21)
