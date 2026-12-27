"""A launch alone, backend availability and profile hashes cannot certify a checkout."""
from contextlib import redirect_stdout
from io import StringIO
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from omp_fluent_mcp.cli import main
from pyfluent_mcp_compat.license_probe import _checkout, _release, check_license


def launcher():
    launch = Mock()
    session = launch.return_value
    session.health_check.is_serving = True
    session.get_fluent_version.return_value.value = "24.2.0"
    return launch


class Checkout(TestCase):
    def test_windows_handle_delay_retries_only_cleanup(self):
        directory = Mock()
        directory.cleanup.side_effect = [PermissionError(), None]
        with patch("pyfluent_mcp_compat.license_probe.time.sleep"):
            self.assertEqual(_release(directory), "released")
            self.assertEqual(directory.cleanup.call_count, 2)
            directory.cleanup.side_effect = PermissionError()
            self.assertEqual(_release(directory), "pending")

    def test_healthy_launched_session_must_exit(self):
        launch = launcher()
        self.assertEqual(_checkout(launch)["status"], "PROBE_PASS")
        self.assertEqual(launch.call_args.kwargs["processor_count"], 1)
        self.assertFalse(launch.call_args.kwargs["start_transcript"])
        launch.return_value.exit.assert_called_once_with()
        for failure in ("health", "version", "exit"):
            launch = launcher()
            session = launch.return_value
            if failure == "health":
                session.health_check.is_serving = None
            elif failure == "version":
                session.get_fluent_version.side_effect = RuntimeError("sensitive")
            else:
                session.exit.side_effect = RuntimeError("sensitive")
            result = _checkout(launch)
            self.assertEqual(result["status"], "UNKNOWN")
            self.assertEqual(result["stage"], failure)
            self.assertNotIn("sensitive", json.dumps(result))
            session.exit.assert_called_once_with()

    def test_no_command_secrets_or_false_pass_from_failed_worker(self):
        launch = Mock(side_effect=OSError(95, "sensitive"))
        failure = _checkout(launch)
        self.assertEqual(failure["error_code"], 95)
        self.assertNotIn("sensitive", json.dumps(failure))
        job = Mock(status="timeout", result=dict(status="PROBE_PASS"), returncode=None, stderr_tail="sensitive")
        with (patch("omp_platform.jobs.batch_runner.BatchSubprocessRunner.run_batch", return_value=job) as run,
              patch("omp_platform.jobs.supervision.workstation_slot")):
            result = check_license(license_file="sensitive")
            self.assertEqual(result["status"], "UNKNOWN")
            self.assertEqual(result["stage"], "timeout")
            self.assertNotIn("sensitive", json.dumps(result))
            self.assertEqual(run.call_args.kwargs["payload"], {})
            run.assert_called_once()

    def test_doctor_only_probes_on_explicit_request(self):
        output = StringIO()
        with (patch("pyfluent_mcp_compat.license_probe.check_license") as probe,
              patch("omp_fluent_mcp.cli.run_doctor", return_value=dict(overall="OK")),
              redirect_stdout(output)):
            self.assertEqual(main(["doctor"]), 0)
            probe.assert_not_called()
            probe.return_value = dict(status="UNKNOWN")
            self.assertEqual(main(["doctor", "--check-license"]), 1)
            probe.assert_called_once()
            probe.return_value = dict(status="PROBE_PASS")
            self.assertEqual(main(["doctor", "--check-license"]), 0)
