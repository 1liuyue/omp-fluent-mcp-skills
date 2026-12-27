"""Do not turn solver oscillation, single excursions or missing data into a transient recommendation."""
from unittest import TestCase

from omp_platform.post.steady_transition import review_transition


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
