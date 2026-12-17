import unittest

from pyfluent_mcp_compat.compatibility import CompatibilityInput, evaluate_compatibility


class CompatibilityReportTests(unittest.TestCase):
    def test_local_sp0_with_sp5_schema_is_unsupported_but_legacy_is_available(self):
        report = evaluate_compatibility(
            CompatibilityInput(
                fluent_version="24.2.0",
                fluent_service_pack=0,
                pyfluent_version="0.43.0",
                mcp_version="0.8.0",
                units_version="0.15.0",
                schema_version="242",
                schema_service_pack=5,
                legacy_verified=True,
            )
        )

        self.assertEqual(report.verdict, "unsupported")
        self.assertEqual(report.runtime_line, "legacy-experimental")
        self.assertIn("fluent-service-pack-below-supported-floor", report.reason_codes)
        self.assertIn("schema-service-pack-mismatch", report.reason_codes)

    def test_verified_read_only_sp0_profile_uses_current_line_without_mutations(self):
        report = evaluate_compatibility(
            CompatibilityInput(
                fluent_version="24.2.0",
                fluent_service_pack=0,
                pyfluent_version="0.43.0",
                mcp_version="0.8.0",
                units_version="0.15.0",
                schema_version="242",
                schema_service_pack=5,
                legacy_verified=True,
                runtime_profile="read-only",
            )
        )

        self.assertEqual(report.verdict, "degraded")
        self.assertEqual(report.runtime_line, "current-experimental-profile")
        self.assertEqual(report.official_support, "unsupported")
        self.assertEqual(report.runtime_compatibility, "verified-read-only")
        self.assertFalse(report.mutations_allowed)
        self.assertIn("runtime-profile-verified-read-only", report.reason_codes)

    def test_verified_mutation_profile_allows_controlled_current_line(self):
        report = evaluate_compatibility(
            CompatibilityInput(
                fluent_version="24.2.0",
                fluent_service_pack=0,
                pyfluent_version="0.43.0",
                mcp_version="0.8.0",
                units_version="0.15.0",
                schema_version="242",
                schema_service_pack=5,
                legacy_verified=True,
                runtime_profile="mutation-verified",
            )
        )

        self.assertEqual(report.verdict, "degraded")
        self.assertEqual(report.runtime_compatibility, "verified-mutations")
        self.assertEqual(report.runtime_line, "current-experimental-profile")
        self.assertTrue(report.mutations_allowed)
        self.assertIn("runtime-profile-verified-mutations", report.reason_codes)


    def test_supported_sp5_line_is_writable(self):
        report = evaluate_compatibility(
            CompatibilityInput(
                fluent_version="24.2.0",
                fluent_service_pack=5,
                pyfluent_version="0.43.0",
                mcp_version="0.8.0",
                units_version="0.15.0",
                schema_version="242",
                schema_service_pack=5,
                legacy_verified=False,
            )
        )

        self.assertEqual(report.verdict, "supported")
        self.assertEqual(report.runtime_line, "current")
        self.assertTrue(report.mutations_allowed)

    def test_core_044_and_mcp_080_dependency_line_is_rejected(self):
        report = evaluate_compatibility(
            CompatibilityInput(
                fluent_version="27.1.0",
                fluent_service_pack=1,
                pyfluent_version="0.44.0",
                mcp_version="0.8.0",
                units_version="0.16.0",
                schema_version="271",
                schema_service_pack=1,
                legacy_verified=False,
            )
        )

        self.assertEqual(report.verdict, "unsupported")
        self.assertIn("official-mcp-core-dependency-conflict", report.reason_codes)

    def test_unknown_schema_version_degrades_instead_of_blocking(self):
        report = evaluate_compatibility(
            CompatibilityInput(
                fluent_version="24.2.0",
                fluent_service_pack=0,
                pyfluent_version="0.43.0",
                mcp_version="0.8.0",
                units_version="0.15.0",
                schema_version=None,
                schema_service_pack=None,
                legacy_verified=True,
                runtime_profile="mutation-verified",
            )
        )
        self.assertEqual(report.verdict, "degraded")
        self.assertIn("schema-version-unknown", report.reason_codes)
        self.assertNotIn("schema-session-version-mismatch", report.reason_codes)
        self.assertEqual(report.runtime_compatibility, "verified-mutations")

    def test_core_045_mcp_011_units_016_on_verified_sp0_profile(self):
        report = evaluate_compatibility(
            CompatibilityInput(
                fluent_version="24.2.0",
                fluent_service_pack=0,
                pyfluent_version="0.45.0",
                mcp_version="0.11.0",
                units_version="0.16.0",
                schema_version="242",
                schema_service_pack=0,
                legacy_verified=False,
                runtime_profile="mutation-verified",
            )
        )
        self.assertEqual(report.verdict, "degraded")
        self.assertEqual(report.official_support, "unsupported")
        self.assertEqual(report.runtime_compatibility, "verified-mutations")
        self.assertTrue(report.mutations_allowed)
        self.assertNotIn("official-mcp-core-dependency-conflict", report.reason_codes)
        self.assertNotIn("pyfluent-units-version-conflict", report.reason_codes)

    def test_core_045_with_units_015_is_blocked(self):
        report = evaluate_compatibility(
            CompatibilityInput(
                fluent_version="24.2.0",
                fluent_service_pack=5,
                pyfluent_version="0.45.0",
                mcp_version="0.11.0",
                units_version="0.15.0",
                schema_version="242",
                schema_service_pack=5,
                legacy_verified=False,
            )
        )
        self.assertEqual(report.verdict, "unsupported")
        self.assertIn("pyfluent-units-version-conflict", report.reason_codes)


if __name__ == "__main__":
    unittest.main()
