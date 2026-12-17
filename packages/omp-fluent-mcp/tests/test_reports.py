import json
import unittest
from pathlib import Path
from pyfluent_mcp_compat.reports import (
    FluxBalanceError,
    parse_surface_integral,
    parse_flux_balance,
)

TABLE = """Area-Weighted Average
              Static Pressure                           [Pa]
------------------------------------------------------------------
                          inlet                          429.11643
                         outlet-2                        401.5
                        wall:1                           12.25
"""

MASS = """Mass Flow Rate                                       [kg/s]
------------------------------------------------------------------
                          inlet                          795.05658
                         outlet                         -795.05655
                                Net                      0.000021052878
"""


class ReportParsingTests(unittest.TestCase):
    def test_surface_integral_table_is_structured(self):
        text = """           Area-Weighted Average
                 Static Pressure [Pa]
---------------- --------------------
 inlet 429.11643
 outlet 12.5
"""
        result = parse_surface_integral(text, operation="area_weighted_avg", field="pressure")
        self.assertEqual(result["units"], "Pa")
        self.assertEqual(
            result["values"],
            [{"surface": "inlet", "value": 429.11643}, {"surface": "outlet", "value": 12.5}],
        )

    def test_surface_names_with_digits_are_not_dropped(self):
        result = parse_surface_integral(TABLE, operation="area_weighted_avg", field="pressure")
        self.assertEqual([v["surface"] for v in result["values"]], ["inlet", "outlet-2", "wall:1"])

    def test_area_average_has_no_summable_net(self):
        text = TABLE + "                                Net                      7.9297993\n"
        result = parse_surface_integral(text, operation="area_weighted_avg", field="pressure")
        self.assertIsNone(result["net"])

    def test_net_row_is_reported_separately_not_as_a_surface(self):
        result = parse_surface_integral(MASS, operation="mass_flow_rate", field="mass_flow_rate")
        self.assertEqual([v["surface"] for v in result["values"]], ["inlet", "outlet"])
        self.assertAlmostEqual(result["net"], 2.1052878e-05)

    def test_surface_names_with_brackets_are_not_dropped(self):
        text = """Mass Flow Rate                                       [kg/s]
------------------------------------------------------------------
                       wall[inlet]                          5.0
                     zone [a]                              -2.5
                                Net                      2.5
"""
        result = parse_surface_integral(text, operation="mass_flow_rate", field="mass_flow_rate")
        self.assertEqual(
            result["values"],
            [{"surface": "wall[inlet]", "value": 5.0}, {"surface": "zone [a]", "value": -2.5}],
        )
        self.assertAlmostEqual(result["net"], 2.5)

    def test_only_header_separator_and_unit_lines_are_excluded(self):
        text = """Area-Weighted Average
              Static Pressure                           [Pa]
---------------- --------------------
 wall[inlet] 5.0
 -x-face -1.5
"""
        result = parse_surface_integral(text, operation="area_weighted_avg", field="pressure")
        self.assertEqual(result["units"], "Pa")
        self.assertEqual(
            result["values"],
            [{"surface": "wall[inlet]", "value": 5.0}, {"surface": "-x-face", "value": -1.5}],
        )

    def test_empty_or_header_only_report_has_no_values(self):
        for text in ("", "Mass Flow Rate                                       [kg/s]\n------\n"):
            with self.subTest(text=text):
                result = parse_surface_integral(
                    text, operation="mass_flow_rate", field="mass_flow_rate"
                )
                self.assertEqual(result["values"], [])
                self.assertIsNone(result["net"])

    def test_flux_balance_signed_net_is_returned_without_a_declared_denominator(self):
        result = parse_flux_balance({"inlet": -10.0, "outlet": 9.9})
        self.assertAlmostEqual(result["net"], -0.1)
        self.assertIsNone(result["denominator"])
        self.assertIsNone(result["denominator_mode"])
        self.assertIsNone(result["relative_imbalance"])
        self.assertEqual(
            result["relative_imbalance_status"], "suppressed-denominator-not-declared"
        )
        self.assertIn("not declared", result["denominator_definition"])

    def test_smallest_boundary_denominator_is_opt_in(self):
        result = parse_flux_balance(
            {"inlet": -10.0, "outlet": 9.9}, denominator="smallest-boundary"
        )
        self.assertAlmostEqual(result["denominator"], 9.9)
        self.assertAlmostEqual(result["relative_imbalance"], abs(-0.1) / 9.9)
        self.assertEqual(result["denominator_mode"], "smallest-boundary")
        self.assertEqual(result["relative_imbalance_status"], "reported")
        self.assertIn("smallest-boundary", result["denominator_definition"])

    def test_total_inflow_denominator_uses_positive_signed_flows(self):
        result = parse_flux_balance(
            {"cold-inlet": 5.0, "hot-inlet": 3.5, "outlet": -8.0},
            denominator="total-inflow",
        )
        self.assertAlmostEqual(result["denominator"], 8.5)
        self.assertAlmostEqual(result["relative_imbalance"], 0.5 / 8.5)
        self.assertEqual(result["denominator_terms"], {"cold-inlet": 5.0, "hot-inlet": 3.5})
        record = result["record"]
        self.assertEqual(record["recomputed_net"], result["net"])
        self.assertEqual(record["relative"], result["relative_imbalance"])
        self.assertEqual(record["denominator"]["mode"], "total-inflow")
        self.assertAlmostEqual(record["denominator"]["value"], 8.5)
        self.assertIsNone(record["net_difference"])
        self.assertEqual(
            [(entry["name"], entry["value"]) for entry in record["surfaces"]],
            [("cold-inlet", 5.0), ("hot-inlet", 3.5), ("outlet", -8.0)],
        )

    def test_skill_record_uses_reported_minus_recomputed(self):
        result = parse_flux_balance(
            {"inlet": 10.0, "outlet": -9.0, "Net": 0.0},
            denominator="total-inflow",
        )
        self.assertAlmostEqual(result["net"], 1.0)
        self.assertAlmostEqual(result["reported_net_delta"], 1.0)
        record = result["record"]
        self.assertAlmostEqual(record["reported_net"], 0.0)
        self.assertAlmostEqual(record["recomputed_net"], 1.0)
        self.assertAlmostEqual(record["net_difference"], -1.0)
        self.assertAlmostEqual(record["denominator"]["value"], 10.0)
        self.assertAlmostEqual(record["relative"], 0.1)

    def test_total_outflow_denominator_uses_negative_signed_flows(self):
        result = parse_flux_balance(
            {"inlet": 8.0, "outlet-a": -5.0, "outlet-b": -2.5},
            denominator="total-outflow",
        )
        self.assertAlmostEqual(result["denominator"], 7.5)
        self.assertAlmostEqual(result["relative_imbalance"], 0.5 / 7.5)
        self.assertEqual(result["denominator_terms"], {"outlet-a": 5.0, "outlet-b": 2.5})

    def test_gross_flow_denominator_uses_every_magnitude(self):
        result = parse_flux_balance(
            {"inlet": 10.0, "outlet": -9.5}, denominator="gross-flow"
        )
        self.assertAlmostEqual(result["denominator"], 19.5)
        self.assertAlmostEqual(result["relative_imbalance"], 0.5 / 19.5)

    def test_reference_denominator_is_used_verbatim(self):
        result = parse_flux_balance(
            {"inlet": 10.0, "outlet": -9.5},
            denominator="reference",
            reference_value=2.0,
        )
        self.assertAlmostEqual(result["denominator"], 2.0)
        self.assertAlmostEqual(result["relative_imbalance"], 0.25)

    def test_reference_denominator_requires_a_positive_finite_value(self):
        for bad in (None, 0.0, -1.0, float("nan"), float("inf"), "x"):
            with self.subTest(bad=bad):
                with self.assertRaises(FluxBalanceError) as raised:
                    parse_flux_balance(
                        {"inlet": 10.0, "outlet": -9.5},
                        denominator="reference",
                        reference_value=bad,
                    )
                self.assertEqual(raised.exception.error_code, "invalid_denominator")
                self.assertTrue(raised.exception.next_step)

    def test_unknown_denominator_is_rejected_with_an_actionable_error(self):
        with self.assertRaises(FluxBalanceError) as raised:
            parse_flux_balance({"inlet": 1.0}, denominator="smallest-nonzero-boundary")
        self.assertEqual(raised.exception.error_code, "invalid_denominator")
        self.assertIn("total-inflow", raised.exception.next_step)

    def test_reference_value_without_reference_denominator_is_rejected(self):
        with self.assertRaises(FluxBalanceError) as raised:
            parse_flux_balance(
                {"inlet": 1.0, "outlet": -1.0},
                denominator="gross-flow",
                reference_value=2.0,
            )
        self.assertEqual(raised.exception.error_code, "invalid_denominator")

    def test_single_sided_balance_never_yields_a_relative_imbalance(self):
        for declared in (None, "smallest-boundary", "gross-flow", "reference"):
            with self.subTest(declared=declared):
                result = parse_flux_balance(
                    {"outlet": -795.05655},
                    denominator=declared,
                    reference_value=1.0 if declared == "reference" else None,
                )
                self.assertTrue(result["single_sided"])
                self.assertIsNone(result["relative_imbalance"])
                self.assertEqual(
                    result["relative_imbalance_status"], "suppressed-single-sided"
                )

    def test_one_sign_across_several_boundaries_is_single_sided(self):
        result = parse_flux_balance(
            {"inlet-a": 5.0, "inlet-b": 2.0}, denominator="gross-flow"
        )
        self.assertTrue(result["single_sided"])
        self.assertEqual(result["single_sided_reason"], "no-outflow-boundaries")
        self.assertIsNone(result["relative_imbalance"])

    def test_flux_balance_ignores_reported_net_row(self):
        result = parse_flux_balance(
            {"inlet": 795.05658, "outlet": -795.05655, "Net": 2.1052878e-05}
        )
        self.assertAlmostEqual(result["net"], 0.00003, places=5)
        self.assertEqual(result["reported_net"], 2.1052878e-05)
        self.assertIn("reported_net_delta", result)
        self.assertNotIn("Net", result["values"])

    def test_flux_balance_reports_delta_against_reported_net(self):
        result = parse_flux_balance(
            {"cold-inlet": 5.0, "hot-inlet": 5.0, "outlet": -10.0, "Net": 0.5}
        )
        self.assertAlmostEqual(result["reported_net_delta"], -0.5)

    def test_flux_balance_zero_only_boundaries_have_no_ratio(self):
        result = parse_flux_balance({"outlet": 0.0}, denominator="smallest-boundary")
        self.assertIsNone(result["relative_imbalance"])
        self.assertIsNone(result["denominator"])
        self.assertEqual(result["relative_imbalance_status"], "suppressed-single-sided")

    def test_denominator_definition_names_the_terms_and_sign_convention(self):
        result = parse_flux_balance(
            {"inlet": 5.0, "outlet": -5.0}, denominator="total-inflow", units="kg/s"
        )
        self.assertIn("inlet", result["denominator_definition"])
        self.assertIn("total-inflow", result["denominator_definition"])
        self.assertIn("inflow", result["sign_convention"])
        self.assertEqual(result["units"], "kg/s")

    def test_non_finite_boundary_value_is_rejected(self):
        with self.assertRaises(FluxBalanceError) as raised:
            parse_flux_balance({"inlet": float("nan")})
        self.assertEqual(raised.exception.error_code, "invalid_flux_value")

    def test_denominator_modes_match_the_shared_vectors(self):
        path = (
            Path(__file__).resolve().parents[3]
            / "tests"
            / "fixtures"
            / "denominator_vectors.json"
        )
        for row in json.loads(path.read_text(encoding="utf-8")):
            flows = {f"s{index}": value for index, value in enumerate(row["surfaces"])}
            result = parse_flux_balance(flows, denominator=row["mode"])
            self.assertAlmostEqual(result["denominator"], row["expected"], msg=row["mode"])
            self.assertAlmostEqual(
                result["record"]["denominator"]["value"], row["expected"], msg=row["mode"]
            )
