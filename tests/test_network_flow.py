"""Pressure, discharge and split sensitivity require like-for-like converged runs."""
import math
from unittest import TestCase
from unittest.mock import patch

from omp_platform.meshing.feedback import prism_adjustment
from omp_platform.post.network_flow import (
    _check_wall_coverage, _compare, _responses, _verify_terminal, _window, network_flow_study,
)


class NetworkFlows(TestCase):
    def test_record_real_mass_failure_without_qualifying_or_accepting_bad_evidence(self):
        metric = dict(metric="mass_balance_rel_err", observed=.002, tolerance=.001, verdict="FAIL")
        balance = dict(overall_verdict="FAIL", matrix=[metric])
        check = dict(verdict="FAIL", reason="no_monitored_convergence", balance=balance,
                     ports={"out": dict(matches=True)}, stages=[dict(limiter="iteration_limit")])
        stage = dict(stop="iteration_limit", completed=60)
        self.assertFalse(_verify_terminal(check, stage, 60, .002, .001))
        for change in (dict(reason="batch_replay_mismatch"), dict(verdict="UNKNOWN"),
                       dict(ports={"out": dict(matches=False)}), dict(stages=[dict(limiter="other")])):
            with self.assertRaises(ValueError):
                _verify_terminal(dict(check, **change), stage, 60, .002, .001)
        for limits in ((70, .002, .001), (60, .002, .003), (60, .0001, .001), (60, .003, .001)):
            with self.assertRaises(ValueError):
                _verify_terminal(check, stage, *limits)
        for change in (dict(observed=math.nan), dict(metric="energy"), dict(verdict="UNKNOWN")):
            bad = dict(balance, matrix=[dict(metric, **change)])
            with self.assertRaises(ValueError):
                _verify_terminal(dict(check, balance=bad), stage, 60, .002, .001)

    def stack(self):
        columns = dict(coverage=1., traced_columns=8, wall_triangles=8, layers=3,
                       traced_prisms=24, growth=dict(max=1.2))
        mesh = dict(mesh_sha256="a"*64, cells=40, tets=16, wall_faces=8, prism_columns=columns,
                    first_height_m=1.e-4, total_depth_m=3.64e-4, layers=3)
        state = dict(mesh_sha256=mesh["mesh_sha256"], cells=40, stop="converged", blockers=["wall_resolution"],
                     outlet_backflow_kg_s={"out": 0.}, y_plus=dict(p95=3.))
        return mesh, state

    def test_correspondence_of_mesh_wall_and_field_is_mandatory(self):
        mesh, _ = self.stack()
        audit = dict(total_count=8, finite_count=8, non_finite_count=0)
        _check_wall_coverage(mesh, audit)
        for change in [dict(total_count=7), dict(finite_count=7), dict(non_finite_count=1)]:
            with self.assertRaisesRegex(ValueError, "coverage"):
                _check_wall_coverage(mesh, dict(audit, **change))
        mesh["prism_columns"]["traced_columns"] = 7
        with self.assertRaisesRegex(ValueError, "coverage"):
            _check_wall_coverage(mesh, audit)

    def test_refinement_keeps_stack_depth_growth_and_budget(self):
        mesh, state = self.stack()
        result = prism_adjustment(mesh, state, 6, 64)
        self.assertEqual(result["decision"], "refine")
        self.assertEqual(result["layers"], 5)
        self.assertEqual(result["estimated_cells_fixed_core"], 56)
        self.assertLessEqual(result["growth"], 1.2)
        self.assertEqual(result["first_height_m"], 5.e-5)
        total = result["first_height_m"] * sum(result["growth"]**i for i in range(result["layers"]))
        self.assertAlmostEqual(total, mesh["total_depth_m"], places=14)
        for limits in ((4, 64), (6, 55)):
            self.assertEqual(prism_adjustment(mesh, state, *limits)["status"], "blocked")
        state.update(y_plus=dict(p95=.9), blockers=[])
        self.assertEqual(prism_adjustment(mesh, state, 6, 64)["decision"], "hold")

    def test_steady_limit_reverse_flow_or_mismatched_wall_never_advises(self):
        mesh, state = self.stack()
        for change in [dict(stop="iteration_limit"), dict(outlet_backflow_kg_s={"out": .03}),
                       dict(blockers=["mass_imbalance"]), dict(outlet_backflow_kg_s={})]:
            self.assertEqual(prism_adjustment(mesh, dict(state, **change), 6, 64)["status"], "blocked")
        for change in [dict(mesh_sha256="x"), dict(y_plus=dict(p95=math.nan))]:
            with self.assertRaises(ValueError):
                prism_adjustment(mesh, dict(state, **change), 6, 64)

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
