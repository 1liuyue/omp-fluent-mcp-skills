import unittest

from pyfluent_mcp_compat.compare import build_compare_plan


class CompareContractTests(unittest.TestCase):
    def test_default_plan_is_headless_sequential_and_version_pinned(self):
        plan = build_compare_plan(product_version="24.2", read_case_parameters={"file_name", "pdf_file_name"})
        self.assertEqual(plan.execution_mode, "sequential")
        self.assertEqual(plan.launch_kwargs["ui_mode"], "no_gui")
        self.assertEqual(plan.launch_kwargs["product_version"], "24.2")
        self.assertEqual(plan.launch_kwargs["processor_count"], 1)
        self.assertNotIn("lightweight_setup", plan.read_kwargs)

    def test_lightweight_setup_is_forwarded_only_when_supported(self):
        plan = build_compare_plan(
            product_version="27.1",
            read_case_parameters={"file_name", "lightweight_setup"},
            prefer_lightweight=True,
        )
        self.assertTrue(plan.read_kwargs["lightweight_setup"])

    def test_missing_product_version_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "product_version"):
            build_compare_plan(product_version="", read_case_parameters={"file_name"})


if __name__ == "__main__":
    unittest.main()
