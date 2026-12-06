import unittest

from pyfluent_mcp_compat.catalog import choose_catalog_policy


class CatalogPolicyTests(unittest.TestCase):
    def test_matching_catalog_uses_catalog_then_live_confirmation(self):
        policy = choose_catalog_policy(session_version="242", catalog_version="242")
        self.assertEqual(policy.mode, "catalog-with-live-confirmation")
        self.assertTrue(policy.require_live_probe_before_write)
        self.assertTrue(policy.allow_near_match)

    def test_mismatched_catalog_is_advisory_and_disables_correction(self):
        policy = choose_catalog_policy(session_version="242", catalog_version="271")
        self.assertEqual(policy.mode, "live-probe-primary")
        self.assertTrue(policy.require_live_probe_before_write)
        self.assertFalse(policy.allow_near_match)
        self.assertEqual(policy.warning_code, "catalog-session-version-mismatch")

    def test_missing_catalog_keeps_live_discovery_available(self):
        policy = choose_catalog_policy(session_version="242", catalog_version=None)
        self.assertEqual(policy.mode, "live-only")
        self.assertFalse(policy.catalog_available)
        self.assertTrue(policy.require_live_probe_before_write)


if __name__ == "__main__":
    unittest.main()
