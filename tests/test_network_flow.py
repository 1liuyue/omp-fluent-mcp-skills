"""Pressure, discharge and split sensitivity require like-for-like converged runs."""
import math
from unittest import TestCase
from unittest.mock import patch

from omp_platform.post.network_flow import _compare, _responses, _window, network_flow_study


class NetworkFlows(TestCase):
    def rows(self, values=(101.6, 100.4, 100.1), scatter=.001):
        return [dict(terminal={"dp": v}, window=dict(ranges={"dp": scatter}),
                     requested_cores=4, blockers=[]) for v in values]

    def ports(self, delta=0):
        conditions = dict(a=dict(kind="velocity-inlet"), b=dict(kind="pressure-outlet"),
                          c=dict(kind="pressure-outlet"))
        return conditions, dict(a=dict(mass_flow_kg_s=10., pressure_pa=7.+delta),
                                b=dict(mass_flow_kg_s=-3., pressure_pa=2.),
                                c=dict(mass_flow_kg_s=-7., pressure_pa=1.))

    def test_pressure_and_fraction_window_uses_full_frozen_span(self):
        conditions, fields = self.ports()
        response, imbalance = _responses(conditions, fields)
        self.assertEqual(response["discharge_kg_s:c"], 7.)
        self.assertEqual(response["split:b"], .3)
        self.assertEqual(response["drop_pa:a:c"], 6.)
        self.assertEqual(imbalance, 0.)
        history = [dict(last=dict(iter=k*10), fluxes=self.ports(k)[1]) for k in range(1,11)]
        stage = dict(batches=history, last=history[-1]["last"])
        policy = dict(window=2, min_span_iterations=50)
        last, window = _window(stage, policy, conditions)
        self.assertEqual(last["drop_pa:a:b"], 15.)
        self.assertEqual(window["samples"], 6)
        self.assertEqual(window["ranges"]["drop_pa:a:b"], 5.)
        history[-2]["window_reset"] = True
        with self.assertRaisesRegex(ValueError, "incomplete"):
            _window(stage, policy, conditions)

    def test_reject_reversal_and_missing_measurement(self):
        conditions, fields = self.ports()
        fields["c"]["mass_flow_kg_s"] = .01
        with self.assertRaisesRegex(ValueError, "direction"):
            _responses(conditions, fields)
        del fields["c"]["pressure_pa"]
        with self.assertRaises(ValueError):
            _responses(conditions, fields)

    def test_ideal_three_grid_response_can_qualify(self):
        d = _compare(self.rows(), [2., 2.])
        self.assertEqual(d["grid_independence"], "EVIDENCE-COMPLETE")
        self.assertAlmostEqual(d["quantities"]["dp"]["gci"]["apparent_order_p"], 2., places=6)

    def test_evidence_gaps_prevent_gci_even_for_regular_sequence(self):
        for reason in ("steady_iteration_limit", "wall_resolution", "mass_imbalance", "flow_warnings",
                       "different_core_requests", "iteration_scatter"):
            rows = self.rows()
            if reason == "different_core_requests":
                rows[0]["requested_cores"] = 1
            elif reason == "iteration_scatter":
                rows[1]["window"]["ranges"]["dp"] = .1
            else:
                rows[2]["blockers"].append(reason)
            d = _compare(rows, [2., 2.])
            self.assertEqual(d["grid_independence"], "UNKNOWN")
            self.assertIsNone(d["quantities"]["dp"]["gci"])
            self.assertIn(reason, d["quantities"]["dp"]["blockers"])

    def test_zero_oscillation_and_nonfinite_refuse_success(self):
        for values in ((1., .25, 0.), (1.,1.,1.), (1.,2.,1.4)):
            self.assertEqual(_compare(self.rows(values,0.), [2.,2.])["grid_independence"], "UNKNOWN")
        with self.assertRaises(ValueError):
            _compare(self.rows((1.,math.nan,2.)), [2.,2.])
        with self.assertRaises(ValueError):
            network_flow_study([1,2,3], [1,2,3], [1,2])

    def test_gci_magnitude_and_asymptotic_ratio_must_also_pass(self):
        with patch("omp_platform.post.network_flow.compute_gci") as calc:
            calc.return_value = dict(mode="gci_valid", asymptotic_ratio=.8)
            d = _compare(self.rows(), [2.,2.])
            self.assertEqual(d["grid_independence"], "UNKNOWN")
            calc.return_value = dict(mode="gci_valid", asymptotic_ratio=1., gci_medium_pct=2.1, gci_fine_pct=1.)
            self.assertEqual(_compare(self.rows(), [2.,2.])["grid_independence"], "FAIL")
