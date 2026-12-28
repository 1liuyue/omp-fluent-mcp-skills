"""An explicit status request cannot be interpreted as scheduling, releasing or scoring."""
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from omp_fluent_mcp.cli_handlers import dispatch_extended_command
from omp_fluent_mcp.cli_parser import build_parser


class ProgressCLI(TestCase):
    def setUp(self):
        self.parser = build_parser()
        self.progress = self.enterContext(patch("omp_fluent_mcp.network_progress.progress"))
        self.enterContext(patch("omp_fluent_mcp.network_queue.schedule", side_effect=AssertionError))
        self.enterContext(patch("omp_platform.studies.workflow_bundle.workflow", side_effect=AssertionError))

    def execute(self, *extra):
        args = self.parser.parse_args(["workflow", "progress", "project/runs/target", "--root", "workspace",
                                       "--request-sha256", "f" * 64, *extra])
        out = []
        code = dispatch_extended_command(args, out.append)
        record, = out
        self.assertIs(record["advisory_only"], True)
        self.assertEqual(record["physical_verdict"], "UNKNOWN")
        return code, record

    def test_single_run_request_and_blocked_status(self):
        for status, expected in [("ok", 0), ("blocked", 2)]:
            self.progress.return_value = {"status": status}
            code, record = self.execute()
            self.assertEqual((code, record["status"]), (expected, status))
            args, = self.progress.call_args.args
            self.assertEqual(args.root, Path("workspace"))
            self.assertEqual(args.request, Path("project/runs/target"))
            self.assertEqual(args.request_sha256, "f" * 64)

    def test_disallowed_options_are_rejected_before_opening_the_run(self):
        for option in ("--plan-sha256", "--output", "--run-id", "--disk-reference",
                       "--manifest-sha256", "--ledger", "--ledger-sha256", "--release",
                       "--prune-obsolete-segments", "--require-numerical", "--require-experiment"):
            extra = [option] if option.startswith(("--prune", "--require")) else [option, "value"]
            with self.subTest(option=option):
                code, record = self.execute(*extra)
                self.assertEqual((code, record["reason"]), (2, "unexpected_progress_arguments"))
        self.progress.assert_not_called()
