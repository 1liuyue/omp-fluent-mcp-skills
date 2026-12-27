"""Do not turn solver oscillation, single excursions or missing data into a transient recommendation."""
from copy import deepcopy
from unittest import TestCase

from omp_platform.post.steady_transition import review_long_windows, review_transition


class TransitionReview(TestCase):
    def setUp(self):
        self.policy = dict(policy_version=3, min_span_iterations=50)
        self.observation = dict(stop="iteration_limit", blockers=["steady_iteration_limit"],
                                outlet_backflow_kg_s={"exit": 0.},
                                last_checks=dict(reasons=["residuals", "unstable_observables"]))
        self.rows = []
        for i in range(1, 13):
            trend = dict(iteration=i*10, first_iteration=max(10, (i-5)*10), trend_ready=i >= 6,
                         signals=["oscillation"] if i >= 6 else [],
                         evidence={"oscillation": {"dp": {}}} if i >= 6 else {})
            self.rows.append(dict(last=dict(iter=i*10), window_reset=False, balanced=True, pathology={},
                                  stability={"dp": {"stable": False}}, diagnosis=trend))

    def review(self):
        return review_transition(dict(batches=self.rows), self.observation, self.policy)

    def test_same_quantity_must_recur_in_independent_windows(self):
        result = self.review()
        self.assertTrue(result["advisory_only"])
        self.assertEqual(result["recurring_observables"], ["dp"])
        self.assertTrue(result["transient_candidate"])
        self.assertLess(result["windows"][0]["end"], result["windows"][1]["start"])
        self.rows[5]["diagnosis"]["evidence"]["oscillation"] = {"residual:continuity": {}}
        self.assertFalse(self.review()["transient_candidate"])
        self.assertEqual(self.review()["action"], "review_unstable_observables")

    def test_recent_pathology_conservation_or_divergence_takes_priority(self):
        self.rows[-1]["balanced"] = False
        self.assertEqual(self.review()["action"], "resolve_conservation")
        self.rows[-1]["pathology"] = {"reversed_flow": {"count": 1}}
        self.assertEqual(self.review()["action"], "review_recent_flow_warnings")
        self.rows[-1]["diagnosis"]["signals"].append("divergence")
        self.assertEqual(self.review()["action"], "review_numerical_stability")
        self.assertFalse(self.review()["transient_candidate"])

    def test_reset_or_insufficient_history_cannot_be_spliced(self):
        self.rows[6]["window_reset"] = True
        self.assertEqual(self.review()["action"], "insufficient_trend_evidence")
        self.rows[-1]["diagnosis"]["first_iteration"] = 10
        with self.assertRaisesRegex(ValueError, "interval"):
            self.review()
        self.policy["policy_version"] = 2
        self.assertFalse(self.review()["transient_candidate"])

    def test_reject_missing_backflow_or_misaligned_evidence(self):
        self.observation["outlet_backflow_kg_s"] = {}
        with self.assertRaisesRegex(ValueError, "reversal"):
            self.review()
        self.rows[-1]["diagnosis"]["iteration"] -= 1
        with self.assertRaisesRegex(ValueError, "unaligned"):
            self.review()


class LongWindows(TestCase):
    def setUp(self):
        limits = {"continuity": .001}
        self.monitor = dict(policy_version=3, batch_iterations=10, window=2, consecutive=3,
                            min_span_iterations=50, residual_limits=limits, max_sample_age_s=30,
                            absolute_tol_kg_s=1.e-8, relative_tol=.001, observables={
                                "dp": dict(role="in", reference_role="out", field="pressure_pa",
                                           absolute_tol=1.e-6, relative_tol=.001)})
        self.spec = dict(solution=dict(stages=[dict(monitor=self.monitor)], residual_criteria=limits),
                         boundaries={"in": dict(kind="velocity-inlet"), "out": dict(kind="pressure-outlet")},
                         bindings={z: dict(zone=z) for z in ("in", "out")},
                         physics=dict(energy=False), fluid={}, tolerances=dict(mass_balance_rel_tol=.001))
        self.rows = [dict(last=dict(iter=n*10, values=dict(continuity=.002 if n % 2 else .0008)),
                          age_s=0., pathology={}, window_reset=False, fluxes={
                              "in": dict(mass_flow_kg_s=1., pressure_pa=100.),
                              "out": dict(mass_flow_kg_s=-1., pressure_pa=0.)}) for n in range(1, 24)]
        self.stage = dict(batches=self.rows, last=deepcopy(self.rows[-1]["last"]))

    def test_disjoint_support_and_no_mutation_of_frozen_stop(self):
        before = deepcopy(self.spec)
        self.rows[0]["pathology"] = {"reversed_flow": {}}
        self.rows[1]["pathology"] = {"reversed_flow": {}}
        self.rows[-2]["fluxes"]["out"]["mass_flow_kg_s"] = -.98
        review = review_long_windows(self.stage, self.spec)
        self.assertEqual(self.spec, before)
        self.assertEqual(review["recurring_observables"], [])
        first, second = review["windows"]
        self.assertEqual([(w["start"], w["end"], w["samples"]) for w in review["windows"]],
                         [(20, 120, 11), (130, 230, 11)])
        self.assertEqual(first["warnings"], {"reversed_flow": 1})
        self.assertEqual(second["mass_failure_batches"], 1)
        self.assertAlmostEqual(second["max_mass_imbalance"], .02)
        self.assertEqual([w["residuals"]["continuity"]["above_limit"] for w in review["windows"]], [5, 6])

    def test_recurring_pressure_requires_both_windows(self):
        for row in self.rows[1::2]:
            row["fluxes"]["in"]["pressure_pa"] = 105.
        self.assertEqual(review_long_windows(self.stage, self.spec)["recurring_observables"], ["target:dp"])
        for row in self.rows[:12]:
            row["fluxes"]["in"]["pressure_pa"] = 100.
        self.assertEqual(review_long_windows(self.stage, self.spec)["recurring_observables"], [])

    def test_missing_evidence_never_counts_as_stability(self):
        self.rows[2]["window_reset"] = True
        missing = review_long_windows(self.stage, self.spec)
        self.assertIsNone(missing["recurring_observables"])
        self.assertEqual(missing["windows"], [])
        self.rows[-4]["last"]["iter"] -= 1
        self.assertEqual(review_long_windows(self.stage, self.spec)["reason"], "irregular_sampling")
        self.rows[-4]["last"]["iter"] += 1
        self.rows[2]["window_reset"] = False
        self.rows[-1]["last"]["values"]["continuity"] = float("nan")
        with self.assertRaisesRegex(ValueError, "nan_or_inf"):
            review_long_windows(self.stage, self.spec)
