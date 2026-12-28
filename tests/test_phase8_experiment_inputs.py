"""Offline protocol checks. All scoring targets here belong to a synthetic source."""
from hashlib import sha256
import json
from math import pi
from pathlib import Path
import unittest

from omp_platform.eval.holdout import Plan, assess_holdout
from omp_platform.eval.instruments import RingLoss, definition_sha256


BASE = Path(__file__).resolve().parents[1] / "benchmarks/holdouts"
PLAN = BASE / "phase8-r8.json"
PIN = "b4289f9e9cb4f376c2979d09d36af6a00f6daf5533912b165f887f4b372f4510"
PROTOCOL = BASE / "tamu_jet-v2-protocol.json"


def digest(key):
    return sha256(key.encode("ascii")).hexdigest()


class ExperimentInputs(unittest.TestCase):
    def test_only_tamu_protocol_changes_and_no_experiment_is_released(self):
        prior = (BASE / "phase8-r7.json").read_bytes()
        self.assertEqual(sha256(prior).hexdigest(),
                         "59d5948e536b9028eec2b10ef2c86aac0f8acd04e44ed5f16ebdd1b96890c109")
        before, after = json.loads(prior), json.loads(PLAN.read_bytes())
        old, new = (p["sources"].pop("tamu_jet") for p in (before, after))
        self.assertEqual(before, after)
        self.assertEqual(new["family"], old["family"])
        raw = PROTOCOL.read_bytes()
        self.assertEqual(sha256(raw).hexdigest(), new["protocol_sha256"])
        protocol = json.loads(raw)
        original = json.loads((BASE / "tamu_jet-protocol.json").read_bytes())
        for key in ("source_url", "condition", "isothermal_confirmed", "nominal_conditions"):
            self.assertEqual(protocol[key], original[key])
        self.assertEqual(protocol["registration"], "candidate")
        self.assertIs(protocol["measurement_values_included"], False)
        self.assertIsNone(protocol["experimental_reference_sha256"])
        self.assertEqual(protocol["gaps"], new["gaps"])
        self.assertTrue({"station_isolation", "absolute_tolerances", "independent_reference_seal"}
                        <= set(new["gaps"]))
        summary = assess_holdout(PLAN, PIN)
        self.assertEqual((summary["sources"], summary["registered"], summary["compared_experiments"]),
                         (12, 0, 0))
        self.assertIsNone(summary["first_round_fraction"])
        self.assertFalse(summary["coverage_met"])
        self.assertEqual(summary["physical_verdict"], "UNKNOWN")

    def test_preserve_drawing_discrepancy_and_check_nominal_inputs(self):
        protocol = json.loads(PROTOCOL.read_bytes())
        geometry = protocol["geometry"]
        gap = (geometry["annular_exit_outer_diameter_mm"]
               - geometry["annular_exit_inner_diameter_mm"]) / 2
        self.assertAlmostEqual(gap, 19.04)
        self.assertAlmostEqual(geometry["annotated_radial_gap_mm"] - gap, 0.01)
        self.assertIn("crown_profile_annular_gap_discrepancy_and_outlet_length", protocol["gaps"])
        inputs = protocol["nominal_conditions"]
        diameter = inputs["jet_diameter_mm"] / 1000
        area = pi * diameter**2 / 4
        flux = inputs["inlet_mass_flow_kg_s"] / area
        self.assertAlmostEqual(area, 0.000285022957, places=12)
        self.assertAlmostEqual(flux, 554.341312, places=6)
        self.assertAlmostEqual(flux * diameter / inputs["inlet_reynolds"], 0.000994182075, places=12)
        self.assertIn("water_properties_and_input_uncertainty", protocol["gaps"])

    def test_reserved_sections_block_direct_targets_and_indirect_taps_across_sources(self):
        plan = json.loads(PLAN.read_bytes())
        protocol = json.loads(PROTOCOL.read_bytes())
        self.assertEqual(protocol["piv"]["y_direction"], "vertical_axial")
        keys = [f"tamu_jet/y_m/{0.0.hex()}", "tamu_jet/supply_flowmeter", "tamu_jet/inlet_temperature"]
        self.assertEqual(protocol["partition"]["excluded_input_station_keys"], keys)
        reserved = plan["sources"]["tamu_jet"]["excluded_input_station_sha256s"]
        self.assertEqual(reserved, [digest(key) for key in keys])

        for case in plan["cases"].values():
            case["input_station_sha256s"] = []
        plan["sources"]["fixture"] = dict(family="fixture", protocol_sha256=digest("fixture"), gaps=[])
        point = dict(quantity="velocity", unit="m/s", absolute_tolerance=1.,
                     station_sha256s=[digest("independent")], definition_sha256=digest("test"))
        registration = dict(source="fixture", reference_sha256=digest("reference"), targets={"v": point})
        plan["cases"]["fixture"] = dict(family="fixture", role="blind", problem_sha256=digest("problem"),
                                        registration=registration, input_station_sha256s=[])
        Plan.model_validate(plan)
        excluded = reserved + plan["sources"]["hurnik_room"]["excluded_input_station_sha256s"]
        for station in excluded:
            point["station_sha256s"] = [station]
            with self.subTest(target=station), self.assertRaisesRegex(ValueError, "input_station_used_for_validation"):
                Plan.model_validate(plan)

        rings = [dict(station_sha256=digest(f"ring{i}"), z_m=float(i), tap_station_sha256s=[digest(f"tap{i}")])
                 for i in (-3, -2, -1, 1, 2, 3)]
        for station in [digest("independent"), *excluded]:
            rings[0]["tap_station_sha256s"] = [station]
            instrument = RingLoss(method="static_ring_ols", target="loss", rings=rings)
            registration["instrument"] = instrument.model_dump()
            registration["targets"] = {"loss": dict(
                quantity="pressure_drop", unit="Pa", absolute_tolerance=1.,
                station_sha256s=instrument.ring_ids(),
                definition_sha256=definition_sha256(instrument, "loss", digest("fixture")))}
            if station in excluded:
                with self.subTest(tap=station), self.assertRaisesRegex(ValueError, "input_station_used_for_validation"):
                    Plan.model_validate(plan)
            else:
                Plan.model_validate(plan)
