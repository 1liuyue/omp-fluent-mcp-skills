"""Static contract tests for the opt-in live MCP stdio smoke (no Fluent)."""
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "live_mcp_smoke.py"
spec = importlib.util.spec_from_file_location("live_mcp_smoke", SCRIPT)
mod = importlib.util.module_from_spec(spec)
sys.modules["live_mcp_smoke"] = mod
spec.loader.exec_module(mod)


class _FakeClient:
    def __init__(self, *, txn_status: str = "committed", surface: str = "wall-4") -> None:
        self.txn_status = txn_status
        self.surface = surface
        self.calls: list[tuple[str, dict]] = []

    def call_tool(self, name: str, arguments: dict | None = None) -> dict:
        args = arguments or {}
        self.calls.append((name, args))
        if name == "apply_cfd_transaction":
            return {"status": "ok", "transaction_status": self.txn_status}
        if name == "inspect_saved_case":
            return {"status": "ok", "surfaces": ["interior-3", self.surface, "velocity-inlet-6"]}
        if name == "solver_status":
            return {"status": "ok", "initialized": True}
        if name == "get_field_data":
            return {"status": "ok", "results": {self.surface: {"stats": {"finite_count": 4}}}}
        if name == "compute_field_reduction":
            return {"status": "ok", "value": 1.25}
        return {"status": "ok"}


class LiveMcpSmokeContractTests(unittest.TestCase):
    def setUp(self):
        mod.CHECKS.clear()

    def _run(self, client, surface=None):
        with tempfile.TemporaryDirectory() as tmp:
            mod._live_write_checks(
                client,
                case=ROOT / "demo" / "models" / "stack_chimney_small_1to50.step",
                data=None,
                surface=surface,
                scratch=Path(tmp),
            )

    def test_field_reads_and_bounded_verified_iterate(self):
        client = _FakeClient()
        self._run(client)
        names = [name for name, _ in client.calls]
        self.assertEqual(
            names,
            [
                "inspect_saved_case", "solver_status", "get_field_data",
                "compute_field_reduction", "apply_cfd_transaction",
            ],
        )
        iter_args = client.calls[-1][1]
        self.assertIn("hybrid_initialize", iter_args["patch_code"])
        self.assertIn("iterate(iter_count=5)", iter_args["patch_code"])
        self.assertEqual(iter_args["verification_probe"], {"monitor_sets": ["residual"]})
        self.assertIn(iter_args["idempotency_key"], iter_args["idempotency_key"])
        self.assertTrue(all(item["ok"] for item in mod.CHECKS), mod.CHECKS)

    def test_explicit_surface_skips_discovery(self):
        client = _FakeClient()
        self._run(client, surface="wall-4")
        names = [name for name, _ in client.calls]
        self.assertNotIn("inspect_saved_case", names)

    def test_rollback_and_commit_are_both_closed(self):
        for status in ("committed", "rolled_back"):
            with self.subTest(status=status):
                mod.CHECKS.clear()
                self._run(_FakeClient(txn_status=status), surface="wall-4")
                check = [item for item in mod.CHECKS if item["name"] == "transaction_iterate_verified"]
                self.assertEqual(len(check), 1)
                self.assertTrue(check[0]["ok"])

    def test_blocked_transaction_is_reported(self):
        self._run(_FakeClient(txn_status="blocked"), surface="wall-4")
        check = [item for item in mod.CHECKS if item["name"] == "transaction_iterate_verified"]
        self.assertFalse(check[0]["ok"])


if __name__ == "__main__":
    unittest.main()
