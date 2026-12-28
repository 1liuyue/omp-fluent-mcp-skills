"""Custody, inclusion and tolerance rules use synthetic data only."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from omp_platform.eval.holdout import assess_holdout


class HoldoutTests(unittest.TestCase):
    def test_public_bend_protocol_adds_only_a_candidate(self):
        base = Path(__file__).resolve().parents[1]/"benchmarks/holdouts"
        plan = base/"phase8-r2.json"
        pin = "03d276c930b9706f76cc0fe7e71695676670c0dd94d01e82ece5bcc68ac1dc15"
        raw = json.loads(plan.read_bytes())
        first = json.loads((base/"phase8.json").read_bytes())
        candidate = raw["sources"].pop("humphrey_0512")
        self.assertEqual(raw,first)
        self.assertTrue(candidate["gaps"])
        protocol = base/"humphrey-0512-protocol.json"
        self.assertEqual(candidate["protocol_sha256"],sha256(protocol.read_bytes()).hexdigest())
        outcome = assess_holdout(plan,pin)
        self.assertEqual(outcome["candidate_families"],5)
        self.assertEqual(outcome["registered"],0)
        self.assertIsNone(outcome["first_round_fraction"])

    def test_catalogue_piv_candidates_cannot_count_as_sealed_experiments(self):
        base = Path(__file__).resolve().parents[1]/"benchmarks/holdouts"
        plan = base/"phase8-r3.json"
        pin = "49446696bfdc547d949b6bef29e8b9837c0a6ecb4fb0fc8903dabea85a73983a"
        raw = json.loads(plan.read_bytes())
        for key in ("pirouette_v3", "li_mixer"):
            candidate = raw["sources"].pop(key)
            data = (base/(key+"-protocol.json")).read_bytes()
            protocol = json.loads(data)
            self.assertEqual(candidate["protocol_sha256"], sha256(data).hexdigest())
            self.assertEqual(candidate["gaps"], protocol["gaps"])
            self.assertIn("independent_reference_seal", candidate["gaps"])
            self.assertIsNone(protocol["experimental_reference_sha256"])
            self.assertIs(protocol["measurement_values_included"], False)
        self.assertEqual(raw, json.loads((base/"phase8-r2.json").read_bytes()))
        outcome = assess_holdout(plan, pin)
        self.assertEqual(outcome["candidate_families"], 7)
        self.assertEqual(outcome["registered"], 0)
        self.assertEqual(outcome["compared_experiments"], 0)
        self.assertFalse(outcome["coverage_met"])
        self.assertIsNone(outcome["first_round_fraction"])

    def test_metadata_revision_is_not_experimental_qualification(self):
        from math import pi

        base = Path(__file__).resolve().parents[1]/"benchmarks/holdouts"
        plan = base/"phase8-r4.json"
        pin = "134e9bbe0a25526d9efaa05fbe03d0bb4b2dce7f86b48dfc8c3078f37466cbf2"
        raw = json.loads(plan.read_bytes())
        old = json.loads((base/"phase8-r3.json").read_bytes())
        protocols = {}
        for key in ("driver_seegmiller_0", "fda_nozzle"):
            candidate = raw["sources"][key]
            data = (base/(key + "-protocol.json")).read_bytes()
            protocol = protocols[key] = json.loads(data)
            self.assertEqual(candidate["protocol_sha256"], sha256(data).hexdigest())
            self.assertEqual(candidate["family"], old["sources"][key]["family"])
            self.assertEqual(candidate["gaps"], protocol["gaps"])
            self.assertTrue(set(old["sources"][key]["gaps"]) <= set(candidate["gaps"]))
            self.assertIn("independent_reference_seal", candidate["gaps"])
            self.assertIsNone(protocol["experimental_reference_sha256"])
            self.assertIs(protocol["measurement_values_included"], False)
            raw["sources"][key] = old["sources"][key]
        self.assertEqual(raw, old)
        table = protocols["driver_seegmiller_0"]["point_audit"]
        self.assertEqual(table["upstream_rows"] + table["downstream_rows"], table["valid_rows"])
        source = protocols["fda_nozzle"]
        meta = source["catalogue"]
        self.assertEqual(len(meta["directions"]) * len(meta["throat_reynolds"]), meta["archive_count"])
        stations = source["partition"]
        self.assertTrue(set(stations["input_z_m"]).isdisjoint(stations["candidate_axis_stations_z_m"]))
        conditions = source["nominal_conditions"]
        for archive in source["screened_archives"]:
            re = 4 * conditions["density_kg_m3"] * archive["nominal_flow_m3_s"] / (
                pi * conditions["throat_diameter_m"] * conditions["dynamic_viscosity_pa_s"])
            self.assertAlmostEqual(re, archive["throat_reynolds"], delta=.01)
        outcome = assess_holdout(plan, pin)
        self.assertEqual(outcome["registered"], 0)
        self.assertFalse(outcome["coverage_met"])
        self.assertIsNone(outcome["first_round_fraction"])

    def save(self, name, obj):
        data = json.dumps(obj, sort_keys=True).encode()
        path = self.root / name
        path.write_bytes(data)
        return path, sha256(data).hexdigest()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        source = dict(family="duct", protocol_sha256="0"*64, gaps=[])
        self.plan = dict(sources={"lab": source}, cases={}, min_cases=2, min_families=2, min_experiments=2)
        self.refs, self.attempts = {}, []
        for i, key in enumerate(("low", "high")):
            problem = str(i+1)*64
            point = dict(unit="1", definition_sha256="c"*64, station_sha256s=["a"*64, "b"*64])
            observation = dict(**point, value=.5, reported_absolute_error=.01)
            target = dict(**point, quantity="split", absolute_tolerance=.05)
            path, digest = self.save(key, dict(problem_sha256=problem, observations={"exit": observation}))
            self.refs[key] = path
            reg = dict(source="lab", reference_sha256=digest, targets={"exit": target})
            self.plan["cases"][key] = dict(family="duct", problem_sha256=problem, role="blind", registration=reg,
                                          input_station_sha256s=[])
            self.attempts.append(dict(case=key, number=1, predictions={"exit": .53}, receipt_sha256=str(i+3)*64))

    def audit(self, attempts=None, refs=None, repeats=None):
        plan, digest = self.save("plan", self.plan)
        ledger, pin = self.save("ledger", dict(plan_sha256=digest, attempts=attempts or []))
        retest_file, retest_pin = (self.save("retests", dict(first_ledger_sha256=pin, attempts=repeats))
                                   if repeats else (None, None))
        return assess_holdout(plan, digest, ledger_file=ledger, ledger_sha256=pin, revealed=refs,
                              retest_file=retest_file, retest_sha256=retest_pin)

    def test_known_work_and_candidates_never_become_holdouts(self):
        self.plan["cases"] = {"old": dict(role="regression", family="duct", problem_sha256="3"*64)}
        result = self.audit()
        self.assertEqual(result["candidate_families"], 1)
        self.assertEqual(result["registered"], 0)
        self.assertIsNone(result["first_round_fraction"])
        self.assertFalse(result["first_round_finalized"])
        self.assertEqual(result["physical_verdict"], "UNKNOWN")
        with self.assertRaisesRegex(ValueError, "unregistered"):
            self.audit([dict(self.attempts[0], case="old")])

    def test_failed_attempt_remains_in_denominator_after_repair(self):
        original, other = self.attempts
        repaired = dict(original, number=2, receipt_sha256="5"*64)
        failed = dict(original, predictions=None, failure="mesh_failed")
        with self.assertRaisesRegex(ValueError, "exclude_retests"):
            self.audit([failed, other, repaired], self.refs)
        with self.assertRaisesRegex(ValueError, "require_original_round"):
            self.audit([failed], None, [repaired])
        result = self.audit([failed, other], self.refs, [repaired])
        self.assertEqual(result["first_round_fraction"], .5)
        self.assertEqual(result["first_round_failures"], 1)
        self.assertEqual(result["retests"][0]["outcome"], "within_tolerance")
        self.assertEqual(result["compared"], 1)
        self.assertFalse(result["coverage_met"])
        self.assertFalse(result["first_round"][1]["points"]["exit"]["within_reported_error"])
        self.assertEqual(result["physical_verdict"], "UNKNOWN")

    def test_failed_cases_remain_sealed_until_a_pinned_prediction_exists(self):
        failed = [dict(item, predictions=None, failure="mesh_failed") for item in self.attempts]
        protected = {"low":self.root/"must-stay-sealed", "high":self.refs["high"]}
        result = self.audit(failed, protected)
        self.assertEqual(result["first_round_failures"],2)
        self.assertEqual(result["first_round_fraction"],0.)
        self.assertEqual(result["compared_experiments"],0)
        mixed = self.audit([failed[0],self.attempts[1]], protected)
        self.assertEqual(mixed["first_round_fraction"],.5)
        retry = dict(failed[0], number=2, receipt_sha256="5"*64)
        again = self.audit(failed, protected, [retry])
        self.assertEqual(again["retests"][0]["outcome"],"failed")
        fixed = dict(self.attempts[0],number=3,receipt_sha256="6"*64)
        with self.assertRaises(FileNotFoundError):
            self.audit(failed, protected, [retry,fixed])
        scored = self.audit(failed,self.refs,[retry,fixed])
        self.assertEqual(scored["retests"][1]["outcome"],"within_tolerance")
        self.assertEqual(scored["first_round_fraction"],0.)
        self.assertEqual(scored["compared_experiments"],0)

    def test_sealed_scores_and_duplicate_families(self):
        result = self.audit(self.attempts)
        self.assertIsNone(result["first_round_fraction"])
        self.assertEqual(result["compared"], 0)
        self.attempts[0]["predictions"]["exit"] = .7
        result = self.audit(self.attempts, self.refs)
        self.assertEqual(result["first_round_failures"], 1)
        self.assertEqual(result["compared"], 2)
        self.assertEqual(result["compared_experiments"], 1)
        self.assertEqual(result["compared_families"], 1)
        self.assertFalse(result["coverage_met"])

    def test_do_not_open_references_before_all_predictions_or_failures(self):
        missing = {"low": self.root/"nonexistent"}
        with self.assertRaisesRegex(ValueError, "first_round_incomplete"):
            self.audit(self.attempts[:1], missing)
        for predictions in ({}, {"exit": None}, {"exit": True}, {"exit": float("nan")}, {"exit": 1.1}):
            self.attempts[0]["predictions"] = predictions
            with self.assertRaises(ValueError):
                self.audit(self.attempts, missing)

    def test_external_hashes_and_identity_are_enforced(self):
        path, pin = self.save("plan", self.plan)
        with self.assertRaisesRegex(ValueError, "external_pin"):
            assess_holdout(path, "f"*64)
        with self.assertRaisesRegex(ValueError, "external_pin"):
            self.audit(self.attempts, {"low": self.refs["high"]})
        with self.assertRaisesRegex(ValueError, "external_pin"):
            assess_holdout(path, pin, ledger_file=path)
        self.plan["sources"]["lab"]["gaps"].append("unknown_unit")
        with self.assertRaisesRegex(ValueError, "unresolved"):
            self.audit()
        self.plan["sources"]["lab"]["gaps"].clear()
        self.plan["cases"]["low"]["problem_sha256"] = "2"*64
        with self.assertRaisesRegex(ValueError, "duplicate_problem"):
            self.audit()

    def test_reject_missing_uncertainty_misaligned_point_and_unit(self):
        original = json.loads(self.refs["low"].read_bytes())
        for change in (dict(reported_absolute_error=0), dict(reported_absolute_error=None),
                       dict(value=float("inf")), dict(unit="Pa"), dict(definition_sha256="d"*64),
                       dict(station_sha256s=["b"*64, "a"*64]), dict(station_sha256s=[])):
            doc = deepcopy(original)
            doc["observations"]["exit"].update(change)
            _, pin = self.save("low", doc)
            self.plan["cases"]["low"]["registration"]["reference_sha256"] = pin
            with self.assertRaises(ValueError):
                self.audit(self.attempts, self.refs)

    def test_boundary_or_fit_stations_excluded_across_cases_before_reveal(self):
        missing = {"low": self.root/"never-open"}
        low = self.plan["cases"]["low"]
        del low["input_station_sha256s"]
        with self.assertRaisesRegex(ValueError, "missing_station_partition"):
            self.audit(self.attempts, missing)
        low["input_station_sha256s"] = ["b"*64]
        with self.assertRaisesRegex(ValueError, "input_station_used"):
            self.audit(self.attempts, missing)
        low["input_station_sha256s"] = ["9"*64]
        self.assertEqual(self.audit(self.attempts, self.refs)["compared"], 2)
        self.plan["cases"]["fit"] = dict(family="duct", role="development", problem_sha256="f"*64,
                                         input_station_sha256s=["a"*64])
        with self.assertRaisesRegex(ValueError, "input_station_used"):
            self.audit(self.attempts, missing)

    def test_input_only_stations_excluded_even_without_an_associated_case(self):
        source = dict(family="side", protocol_sha256="7"*64, gaps=["unresolved"],
                      excluded_input_station_sha256s=["a"*64])
        self.plan["sources"]["upstream"] = source
        with self.assertRaisesRegex(ValueError, "input_station_used"):
            self.audit()
        source["excluded_input_station_sha256s"] = ["9"*64]*2
        with self.assertRaisesRegex(ValueError, "duplicate_source_input_station"):
            self.audit()
        source["excluded_input_station_sha256s"] = ["9"*64]
        self.assertEqual(self.audit()["registered"], 2)

    def test_missing_or_duplicate_target_stations_refuse_registration(self):
        point = self.plan["cases"]["high"]["registration"]["targets"]["exit"]
        del point["station_sha256s"]
        with self.assertRaises(ValueError):
            self.audit()
        point["station_sha256s"] = ["a"*64, "a"*64]
        with self.assertRaisesRegex(ValueError, "duplicate_measurement_station"):
            self.audit()

    def test_missing_other_case_partition_refuses_reveal_before_opening_files(self):
        fit = dict(family="duct", role="development", problem_sha256="f"*64)
        self.plan["cases"]["fit"] = fit
        with self.assertRaisesRegex(ValueError, "missing_station_partition"):
            self.audit(self.attempts, {"low": self.root/"never-open"})
        fit["input_station_sha256s"] = []
        self.assertEqual(self.audit(self.attempts, self.refs)["compared"], 2)

    def test_one_station_cannot_define_a_pressure_drop_or_discharge_split(self):
        point = self.plan["cases"]["high"]["registration"]["targets"]["exit"]
        point["station_sha256s"] = ["a"*64]
        for quantity, unit in (("pressure_drop", "Pa"), ("split", "1")):
            point.update(quantity=quantity, unit=unit)
            with self.assertRaisesRegex(ValueError, "incomplete_port_measurement"):
                self.audit(self.attempts, {"high": self.root/"never-open"})
        point.update(quantity="velocity", unit="m/s")
        self.assertEqual(self.audit()["registered"], 2)

    def test_reused_receipt_or_retest_without_original_rejected(self):
        for trial in (dict(self.attempts[0], number=2), dict(self.attempts[0], receipt_sha256="4"*64)):
            with self.assertRaises(ValueError):
                self.audit([trial, self.attempts[1]], self.refs)

    def test_duplicate_fields_are_not_last_write_wins(self):
        data = b'{"cases": {}, "cases": {}}'
        path = self.root/"invalid"
        path.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "duplicate_json_key"):
            assess_holdout(path, sha256(data).hexdigest())
