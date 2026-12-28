"""The evidence-only branch of mesh-route cannot invoke live routing or create a Run."""
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from omp_fluent_mcp.cli_handlers import dispatch_extended_command
from omp_fluent_mcp.cli_parser import build_parser


class MeshReviewCli(TestCase):
    def setUp(self):
        self.parser = build_parser()
        self.review = self.enterContext(patch("omp_platform.geometry.mesh_route_review.review_mesh_routes"))
        self.enterContext(patch("omp_fluent_mcp.cli_handlers.load_config", side_effect=AssertionError))
        self.enterContext(patch("omp_platform.meshing.routing.route_step", side_effect=AssertionError))

    def execute(self, *argv):
        args = self.parser.parse_args(["mesh-route", "target", *argv])
        out = []
        code = dispatch_extended_command(args, out.append)
        result, = out
        self.assertIs(result["mesh_qualified"], False)
        self.assertEqual(result["physical_verdict"], "UNKNOWN")
        return code, result

    def test_offline_only_and_no_guessing_inputs(self):
        for options, expected in [
            (["--evidence-run", "aux"], "review_features_required"),
            (["--review-features", "features", "--new-run", "new"], "offline_review_incompatible_options"),
            (["--config-path", "config", "--review-features", "features"], "offline_review_incompatible_options"),
        ]:
            with self.subTest(options=options):
                code, result = self.execute(*options)
                self.assertEqual((code, result["status"], result["reason"]), (2, "blocked", expected))
        self.review.assert_not_called()

    def test_only_advisory_returns_zero(self):
        for status in ("advisory", "blocked", "confirmation_required", "unknown"):
            with self.subTest(status=status):
                self.review.return_value = dict(status=status)
                code, result = self.execute("--review-features", "features", "--evidence-run", "aux",
                                            "--refinements", "local")
                self.assertEqual(code, 0 if status == "advisory" else 2)
                self.assertEqual(result["status"], status)
                self.review.assert_called_with(Path("target"), Path("features"), evidence_run=Path("aux"),
                                               refinements=Path("local"))
