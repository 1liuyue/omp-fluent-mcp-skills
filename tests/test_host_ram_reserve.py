"""Admission, runtime and per-job limits are distinct and compared before display rounding."""
import os
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from omp_platform.jobs import supervision as budget
from omp_platform.store import RunStoreError


class HostReserve(TestCase):
    def setUp(self):
        self.root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("OMP_FLUENT_MIN_AVAILABLE_RAM_GB", None)
        self.host = self.enterContext(patch.object(budget.psutil, "virtual_memory")).return_value
        self.slots = self.enterContext(patch.object(budget, "reserved_workstation_resources",
                                                   return_value={"reserved_ram_gb": 0.5}))
        self.memory = self.enterContext(patch.object(budget, "worker_memory", return_value={"rss_bytes": 100}))
        self.limits = dict(max_cores=4, max_ram_gb=6)

    def test_advisory_and_launch_share_one_byte_threshold_with_other_slot_and_cell_estimate(self):
        self.host.available = 5_600_000_000
        def preview():
            return budget.host_budget_advisory(self.root, self.limits, cell_count=250_000)

        ok = preview()
        self.assertTrue(ok["would_pass_admission"])
        self.assertEqual(ok["min_available_ram_gb"], 1)
        self.assertEqual(ok["effective_available_ram_gb"], 4.1)
        self.assertEqual(ok["admission_floor_gb"], 4.1)
        budget.check_budget(self.root, self.limits, 0, admission=True, cell_count=250_000)
        extra = budget.host_budget_advisory(self.root, self.limits, cell_count=250_001)
        self.assertEqual(extra["admission_shortfall_bytes"], 1_200)
        self.host.available -= 1
        low = preview()
        self.assertFalse(low["would_pass_admission"])
        self.assertEqual(low["admission_shortfall_bytes"], 1)
        with self.assertRaisesRegex(RunStoreError, "^insufficient_available_memory$"):
            budget.check_budget(self.root, self.limits, 0, admission=True, cell_count=250_000)
        self.memory.assert_called_once()

    def test_runtime_uses_live_available_once_and_preserves_separate_worker_cap(self):
        self.host.available = 1_000_000_000
        self.assertEqual(budget.check_budget(self.root, self.limits, 1)[0], 100)
        self.memory.return_value = {"rss_bytes": 6_000_000_001}
        with self.assertRaises(budget.MemoryBudgetExceeded):
            budget.check_budget(self.root, self.limits, 2)
        self.host.available -= 1
        for limits in [self.limits, {}]:
            with self.assertRaisesRegex(RunStoreError, "host_memory_reserve_breached: available_bytes=999999999"):
                budget.check_budget(self.root, limits, 3)
        self.slots.assert_not_called()

    def test_no_worker_cap_still_reserves_host_memory_and_invalid_config_fails_closed(self):
        self.host.available = 1_200_000_000
        os.environ["OMP_FLUENT_MIN_AVAILABLE_RAM_GB"] = "1.25"
        preview = budget.host_budget_advisory(self.root, {})
        self.assertEqual(preview["admission_floor_gb"], 2.2)
        self.assertEqual(preview["admission_shortfall_bytes"], 2_750_000_000)
        with self.assertRaisesRegex(RunStoreError, "insufficient_available_memory"):
            budget.check_budget(self.root, {}, 0, admission=True)
        with self.assertRaisesRegex(RunStoreError, "reserve_bytes=1250000000"):
            budget.check_budget(self.root, {}, 1)
        for value in ("", "NaN", "inf", "-1", "0", "0.999999999", "1e300", "invalid"):
            os.environ["OMP_FLUENT_MIN_AVAILABLE_RAM_GB"] = value
            with self.subTest(value=value), self.assertRaisesRegex(RunStoreError, "invalid_min_available_ram_gb"):
                budget.host_budget_advisory(self.root, {})
            with self.assertRaisesRegex(RunStoreError, "invalid_min_available_ram_gb"):
                budget.check_budget(self.root, {}, 1)

    def test_disk_preview_does_not_round_shortfall_to_zero(self):
        self.host.available = 8_000_000_000
        with patch.object(budget.shutil, "disk_usage") as disk:
            disk.return_value.free = 1_999_999_999
            limits = dict(min_free_disk_gb=2)
            self.assertFalse(budget.host_budget_advisory(self.root, limits)["would_pass_admission"])
            with self.assertRaisesRegex(RunStoreError, "insufficient_disk"):
                budget.check_budget(self.root, limits, 0, admission=True)
